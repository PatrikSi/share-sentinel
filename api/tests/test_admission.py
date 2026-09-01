from __future__ import annotations

import redis
from app.services.admission import AdmissionBackendUnavailable, LeaseAdmission


class _Redis:
    def __init__(self, acquire_results: list[int] | None = None) -> None:
        self.acquire_results = list(acquire_results or [1])
        self.eval_calls: list[tuple] = []
        self.removed: list[tuple[str, str]] = []
        self.fail = False

    def eval(self, *args):
        if self.fail:
            raise redis.RedisError("unavailable")
        self.eval_calls.append(args)
        if "ZCARD" in args[0]:
            return self.acquire_results.pop(0)
        return 1

    def zrem(self, key: str, member: str):
        if self.fail:
            raise redis.RedisError("unavailable")
        self.removed.append((key, member))


def test_local_admission_is_bounded_and_release_is_idempotent() -> None:
    admission = LeaseAdmission(1)
    lease = admission.acquire("first")

    assert lease is not None
    assert admission.acquire("second") is None
    assert admission.active == 1

    lease.release()
    lease.release()
    assert admission.active == 0


def test_distributed_admission_acquires_renews_and_releases_lease() -> None:
    redis_client = _Redis()
    admission = LeaseAdmission(
        2,
        redis_client=redis_client,
        namespace="admission:test",
        lease_seconds=90,
    )

    lease = admission.acquire("export-1")

    assert lease is not None
    assert lease.renew() is True
    lease.release()
    assert admission.active == 0
    assert redis_client.removed == [("admission:test", "export-1")]


def test_distributed_capacity_rejection_releases_local_slot() -> None:
    admission = LeaseAdmission(1, redis_client=_Redis([0]), lease_seconds=60)

    assert admission.acquire("full") is None
    assert admission.active == 0


def test_distributed_backend_failure_fails_closed_without_leaking_local_slot() -> None:
    redis_client = _Redis()
    redis_client.fail = True
    admission = LeaseAdmission(1, redis_client=redis_client, lease_seconds=60)

    try:
        admission.acquire("failed")
    except AdmissionBackendUnavailable:
        pass
    else:
        raise AssertionError("backend failure must fail closed")

    assert admission.active == 0
