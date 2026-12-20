from __future__ import annotations

import logging
import threading
import uuid

import redis

from app.safe_logging import log_safe_exception

logger = logging.getLogger("share_sentinel.admission")

_ACQUIRE_LEASE_SCRIPT = """
local redis_time = redis.call('TIME')
local now_ms = (redis_time[1] * 1000) + math.floor(redis_time[2] / 1000)
local expires_ms = now_ms + (tonumber(ARGV[3]) * 1000)
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now_ms)
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[1]) then
    return 0
end
local inserted = redis.call('ZADD', KEYS[1], 'NX', expires_ms, ARGV[2])
if inserted == 1 then
    redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3]) + 60)
end
return inserted
"""

_RENEW_LEASE_SCRIPT = """
local redis_time = redis.call('TIME')
local now_ms = (redis_time[1] * 1000) + math.floor(redis_time[2] / 1000)
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now_ms)
if not redis.call('ZSCORE', KEYS[1], ARGV[1]) then
    return 0
end
redis.call('ZADD', KEYS[1], 'XX', now_ms + (tonumber(ARGV[2]) * 1000), ARGV[1])
redis.call('EXPIRE', KEYS[1], tonumber(ARGV[2]) + 60)
return 1
"""


class AdmissionBackendUnavailable(RuntimeError):
    """The shared admission backend could not make a safe decision."""


class AdmissionLease:
    def __init__(self, admission: LeaseAdmission, lease_id: str) -> None:
        self._admission = admission
        self.lease_id = lease_id
        self.lease_seconds = admission.lease_seconds
        self._released = False
        self._lock = threading.Lock()

    def renew(self) -> bool:
        with self._lock:
            if self._released:
                return False
            return self._admission._renew(self.lease_id)

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        self._admission._release(self.lease_id)


class LeaseAdmission:
    """Process-local and optional Redis-backed leased concurrency admission.

    The local guard bounds work within one API process. The Redis sorted set
    enforces the same cap across replicas and automatically evicts leases left
    behind by crashed processes.
    """

    def __init__(
        self,
        limit: int,
        *,
        redis_client: redis.Redis | None = None,
        namespace: str = "admission:leases",
        lease_seconds: int = 300,
    ) -> None:
        if limit <= 0:
            raise ValueError("limit must be greater than zero")
        if lease_seconds < 30:
            raise ValueError("lease_seconds must be at least 30")
        self.limit = limit
        self.lease_seconds = lease_seconds
        self._redis = redis_client
        self._key = namespace
        self._active = 0
        self._lock = threading.Lock()

    def try_acquire(self) -> bool:
        """Acquire only the process-local slot (kept for small local callers)."""

        with self._lock:
            if self._active >= self.limit:
                return False
            self._active += 1
            return True

    def acquire(self, lease_id: str | None = None) -> AdmissionLease | None:
        normalized_lease_id = str(lease_id or uuid.uuid4())
        if not self.try_acquire():
            return None

        if self._redis is not None:
            try:
                acquired = int(
                    self._redis.eval(
                        _ACQUIRE_LEASE_SCRIPT,
                        1,
                        self._key,
                        self.limit,
                        normalized_lease_id,
                        self.lease_seconds,
                    )
                    or 0
                )
            except redis.RedisError as exc:
                self.release()
                raise AdmissionBackendUnavailable("shared admission backend unavailable") from exc
            if acquired != 1:
                self.release()
                return None

        return AdmissionLease(self, normalized_lease_id)

    def _renew(self, lease_id: str) -> bool:
        if self._redis is None:
            return True
        try:
            return bool(
                int(
                    self._redis.eval(
                        _RENEW_LEASE_SCRIPT,
                        1,
                        self._key,
                        lease_id,
                        self.lease_seconds,
                    )
                    or 0
                )
            )
        except redis.RedisError as exc:
            log_safe_exception(logger, "admission_lease_renewal_failed", exc)
            return False

    def _release(self, lease_id: str) -> None:
        try:
            if self._redis is not None:
                try:
                    self._redis.zrem(self._key, lease_id)
                except redis.RedisError as exc:
                    # The lease has a bounded TTL, so backend failure cannot leak
                    # capacity permanently.
                    log_safe_exception(logger, "admission_lease_release_failed", exc)
        finally:
            self.release()

    def release(self) -> None:
        with self._lock:
            if self._active <= 0:
                logger.error("admission_release_without_local_slot namespace=%s", self._key)
                return
            self._active -= 1

    @property
    def active(self) -> int:
        with self._lock:
            return self._active
