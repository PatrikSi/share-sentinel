from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, build_opener
from urllib.request import Request as URLRequest

import jwt
import redis
from jwt import InvalidTokenError, PyJWK
from pydantic import EmailStr, TypeAdapter, ValidationError

from app import metrics
from app.config import Settings
from app.safe_logging import log_safe_exception

logger = logging.getLogger("share_sentinel.oidc")
_EMAIL_ADAPTER = TypeAdapter(EmailStr)
_ALLOWED_ID_TOKEN_ALGORITHMS = frozenset(
    {
        "RS256",
        "RS384",
        "RS512",
        "PS256",
        "PS384",
        "PS512",
        "ES256",
        "ES384",
        "ES512",
    }
)
_JWKS_FORCE_REFRESH_MIN_INTERVAL_SECONDS = 5.0
_JWKS_FAILURE_BACKOFF_SECONDS = 5.0


class OIDCError(RuntimeError):
    def __init__(self, public_message: str, *, code: str, retry_after_seconds: int | None = None) -> None:
        super().__init__(public_message)
        self.public_message = public_message
        self.code = code
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True)
class OIDCState:
    nonce: str
    verifier: str
    correlation: str
    next_path: str


@dataclass(frozen=True)
class OIDCIdentity:
    issuer: str
    subject: str
    email: str | None
    claims: dict[str, Any]
    email_error_code: str | None = None


@dataclass
class _JWKSFlight:
    event: threading.Event
    result: dict[str, Any] | None = None
    error: tuple[str, str] | None = None


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


_http_opener = build_opener(_NoRedirect())
_jwks_lock = threading.Lock()
_jwks_cache: dict[str, tuple[float, float, dict[str, Any]]] = {}
_jwks_inflight: dict[str, _JWKSFlight] = {}
_jwks_retry_after: dict[str, tuple[float, str, str]] = {}
_token_exchange_lock = threading.Lock()
_token_exchange_gates: dict[int, threading.BoundedSemaphore] = {}
_token_exchange_retry_after: dict[str, float] = {}


def normalize_next_path(raw: str | None) -> str:
    candidate = str(raw or "").strip()
    if (
        not candidate
        or not candidate.startswith("/")
        or candidate.startswith("//")
        or "\\" in candidate
        or any(ord(character) < 32 or ord(character) == 127 for character in candidate)
        or len(candidate) > 2048
    ):
        return "/projects"
    parsed = urlsplit(candidate)
    if parsed.scheme or parsed.netloc:
        return "/projects"
    return candidate


def create_authorization_request(redis_client: redis.Redis, settings: Settings, next_path: str) -> tuple[str, str]:
    _require_enabled(settings)
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    correlation = secrets.token_urlsafe(32)
    payload = json.dumps(
        {
            "nonce": nonce,
            "verifier": verifier,
            "correlation": correlation,
            "next_path": normalize_next_path(next_path),
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    try:
        stored = redis_client.set(
            _state_key(state),
            payload,
            ex=settings.oidc_state_ttl_seconds,
            nx=True,
        )
    except redis.RedisError as exc:
        raise OIDCError("Single sign-on is temporarily unavailable. Try again shortly.", code="state_unavailable") from exc
    if not stored:
        raise OIDCError("Single sign-on could not be initialized. Try again.", code="state_collision")

    challenge = _base64url(hashlib.sha256(verifier.encode("ascii")).digest())
    query = urlencode(
        {
            "response_type": "code",
            "client_id": str(settings.oidc_client_id),
            "redirect_uri": str(settings.oidc_redirect_uri),
            "scope": settings.oidc_scopes,
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    separator = "&" if "?" in str(settings.oidc_authorization_endpoint) else "?"
    return f"{settings.oidc_authorization_endpoint}{separator}{query}", correlation


def consume_authorization_state(
    redis_client: redis.Redis,
    settings: Settings,
    *,
    state: str,
    correlation: str | None,
) -> OIDCState:
    if not state or len(state) > 512:
        raise OIDCError("The single sign-on response has invalid state.", code="invalid_state")
    try:
        raw = redis_client.getdel(_state_key(state))
    except redis.RedisError as exc:
        raise OIDCError("Single sign-on state could not be verified. Try again.", code="state_unavailable") from exc
    if not raw:
        raise OIDCError("The single sign-on request expired or was already used.", code="expired_state")
    try:
        payload = json.loads(raw)
        stored_correlation = str(payload["correlation"])
        nonce = str(payload["nonce"])
        verifier = str(payload["verifier"])
        next_path = normalize_next_path(payload.get("next_path"))
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise OIDCError("The single sign-on request state is invalid.", code="invalid_state") from exc
    if not correlation or len(correlation) > 512 or not secrets.compare_digest(
        correlation.encode("utf-8"),
        stored_correlation.encode("utf-8"),
    ):
        raise OIDCError("The single sign-on response did not match this browser.", code="browser_mismatch")
    return OIDCState(
        nonce=nonce,
        verifier=verifier,
        correlation=stored_correlation,
        next_path=next_path,
    )


def exchange_code(settings: Settings, *, code: str, verifier: str, nonce: str) -> OIDCIdentity:
    _require_enabled(settings)
    if not code or len(code) > 8192:
        raise OIDCError("The identity provider returned an invalid authorization code.", code="invalid_code")
    token_endpoint = str(settings.oidc_token_endpoint)
    retry_after = _token_exchange_backoff_remaining(token_endpoint)
    if retry_after is not None:
        metrics.record_oidc_token_exchange_rejected("backoff")
        raise OIDCError(
            "The identity provider is temporarily unavailable. Try again shortly.",
            code="provider_unavailable",
            retry_after_seconds=retry_after,
        )

    gate = _token_exchange_gate(settings.oidc_token_exchange_max_concurrent)
    if not gate.acquire(blocking=False):
        metrics.record_oidc_token_exchange_rejected("busy")
        raise OIDCError(
            "Single sign-on is busy. Try again shortly.",
            code="provider_busy",
            retry_after_seconds=settings.oidc_token_failure_backoff_seconds,
        )
    metrics.record_oidc_token_exchange_started()
    try:
        identity = _exchange_code_with_provider(
            settings,
            code=code,
            verifier=verifier,
            nonce=nonce,
        )
    except OIDCError as exc:
        if exc.code == "provider_unavailable":
            _set_token_exchange_backoff(token_endpoint, settings.oidc_token_failure_backoff_seconds)
            if exc.retry_after_seconds is None:
                exc.retry_after_seconds = settings.oidc_token_failure_backoff_seconds
        metrics.record_oidc_token_exchange_finished("failed")
        raise
    except Exception:
        metrics.record_oidc_token_exchange_finished("failed")
        raise
    else:
        _clear_token_exchange_backoff(token_endpoint)
        metrics.record_oidc_token_exchange_finished("succeeded")
        return identity
    finally:
        gate.release()


def _exchange_code_with_provider(
    settings: Settings,
    *,
    code: str,
    verifier: str,
    nonce: str,
) -> OIDCIdentity:
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": str(settings.oidc_redirect_uri),
        "client_id": str(settings.oidc_client_id),
        "code_verifier": verifier,
    }
    headers = {"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"}
    if settings.oidc_client_auth_method == "client_secret_post":
        form["client_secret"] = str(settings.oidc_client_secret)
    else:
        basic_id = quote_plus(str(settings.oidc_client_id), safe="")
        basic_secret = quote_plus(str(settings.oidc_client_secret), safe="")
        headers["Authorization"] = "Basic " + base64.b64encode(f"{basic_id}:{basic_secret}".encode()).decode("ascii")

    token_payload = _request_json(
        str(settings.oidc_token_endpoint),
        settings,
        data=urlencode(form).encode("ascii"),
        headers=headers,
    )
    id_token = token_payload.get("id_token")
    if not isinstance(id_token, str) or not id_token:
        raise OIDCError("The identity provider did not return an ID token.", code="missing_id_token")
    claims = _validate_id_token(id_token, nonce=nonce, settings=settings)
    return _identity_from_claims(claims, settings)


def _token_exchange_gate(capacity: int) -> threading.BoundedSemaphore:
    with _token_exchange_lock:
        gate = _token_exchange_gates.get(capacity)
        if gate is None:
            gate = threading.BoundedSemaphore(capacity)
            _token_exchange_gates[capacity] = gate
        return gate


def _token_exchange_backoff_remaining(token_endpoint: str) -> int | None:
    now = time.monotonic()
    with _token_exchange_lock:
        retry_at = _token_exchange_retry_after.get(token_endpoint)
        if retry_at is None:
            return None
        remaining = retry_at - now
        if remaining <= 0:
            _token_exchange_retry_after.pop(token_endpoint, None)
            return None
        return max(1, math.ceil(remaining))


def _set_token_exchange_backoff(token_endpoint: str, seconds: int) -> None:
    with _token_exchange_lock:
        _token_exchange_retry_after[token_endpoint] = max(
            _token_exchange_retry_after.get(token_endpoint, 0.0),
            time.monotonic() + seconds,
        )


def _clear_token_exchange_backoff(token_endpoint: str) -> None:
    with _token_exchange_lock:
        _token_exchange_retry_after.pop(token_endpoint, None)


def identity_key(issuer: str, subject: str) -> str:
    return hashlib.sha256(f"{issuer}\0{subject}".encode("utf-8")).hexdigest()


def issuer_key(issuer: str) -> str:
    return hashlib.sha256(issuer.encode("utf-8")).hexdigest()


def _validate_id_token(id_token: str, *, nonce: str, settings: Settings) -> dict[str, Any]:
    try:
        header = jwt.get_unverified_header(id_token)
    except InvalidTokenError as exc:
        raise OIDCError("The identity provider returned an invalid ID token.", code="invalid_id_token") from exc
    algorithm = header.get("alg")
    key_id = header.get("kid")
    if algorithm not in _ALLOWED_ID_TOKEN_ALGORITHMS or (
        key_id is not None and (not isinstance(key_id, str) or not key_id)
    ):
        raise OIDCError("The identity provider used an unsupported ID-token key.", code="unsupported_id_token")

    jwk_data = _matching_jwk(settings, key_id, algorithm=algorithm, force_refresh=False)
    if jwk_data is None:
        jwk_data = _matching_jwk(settings, key_id, algorithm=algorithm, force_refresh=True)
    if jwk_data is None:
        raise OIDCError("The identity provider signing key is not available.", code="signing_key_unavailable")
    if jwk_data.get("use") not in {None, "sig"}:
        raise OIDCError("The identity provider key is not a signing key.", code="invalid_signing_key")
    key_operations = jwk_data.get("key_ops")
    if key_operations is not None and (not isinstance(key_operations, list) or "verify" not in key_operations):
        raise OIDCError("The identity provider key cannot verify signatures.", code="invalid_signing_key")
    if jwk_data.get("alg") not in {None, algorithm}:
        raise OIDCError("The identity provider key algorithm does not match the token.", code="invalid_signing_key")
    try:
        key = PyJWK.from_dict(jwk_data, algorithm=algorithm).key
        claims = jwt.decode(
            id_token,
            key,
            algorithms=[algorithm],
            audience=str(settings.oidc_client_id),
            issuer=str(settings.oidc_issuer),
            leeway=settings.oidc_clock_skew_seconds,
            options={"require": ["exp", "iat", "iss", "sub", "aud", "nonce"]},
        )
    except (InvalidTokenError, ValueError) as exc:
        raise OIDCError("The identity provider ID token could not be verified.", code="invalid_id_token") from exc
    token_nonce = claims.get("nonce")
    if not isinstance(token_nonce, str) or len(token_nonce) > 512 or not secrets.compare_digest(
        token_nonce.encode("utf-8"),
        nonce.encode("utf-8"),
    ):
        raise OIDCError("The identity provider response has an invalid nonce.", code="invalid_nonce")
    audience = claims.get("aud")
    authorized_party = claims.get("azp")
    if isinstance(audience, list) and len(audience) > 1:
        if not isinstance(authorized_party, str) or authorized_party != str(settings.oidc_client_id):
            raise OIDCError(
                "The identity provider response has an invalid authorized party.",
                code="invalid_authorized_party",
            )
    elif authorized_party is not None and authorized_party != str(settings.oidc_client_id):
        raise OIDCError(
            "The identity provider response has an invalid authorized party.",
            code="invalid_authorized_party",
        )
    return claims


def _matching_jwk(
    settings: Settings,
    key_id: str | None,
    *,
    algorithm: str,
    force_refresh: bool,
) -> dict[str, Any] | None:
    jwks = _load_jwks(settings, force_refresh=force_refresh)
    keys = jwks.get("keys")
    if not isinstance(keys, list) or len(keys) > 100:
        raise OIDCError("The identity provider returned an invalid key set.", code="invalid_jwks")
    if key_id is not None:
        matches = [entry for entry in keys if isinstance(entry, dict) and entry.get("kid") == key_id]
    else:
        matches = [
            entry
            for entry in keys
            if isinstance(entry, dict) and _jwk_can_verify_algorithm(entry, algorithm)
        ]
        if len(matches) > 1:
            raise OIDCError(
                "The identity provider did not identify one unambiguous signing key.",
                code="ambiguous_signing_key",
            )
    if len(matches) != 1:
        return None
    return matches[0]


def _jwk_can_verify_algorithm(jwk_data: dict[str, Any], algorithm: str) -> bool:
    if jwk_data.get("use") not in {None, "sig"}:
        return False
    key_operations = jwk_data.get("key_ops")
    if key_operations is not None and (
        not isinstance(key_operations, list) or "verify" not in key_operations
    ):
        return False
    if jwk_data.get("alg") not in {None, algorithm}:
        return False
    try:
        PyJWK.from_dict(jwk_data, algorithm=algorithm)
    except Exception:  # noqa: BLE001 - third-party JWK parsers expose several backend-specific errors.
        return False
    return True


def _load_jwks(settings: Settings, *, force_refresh: bool) -> dict[str, Any]:
    uri = str(settings.oidc_jwks_uri)
    now = time.monotonic()
    leader = False
    with _jwks_lock:
        cached = _jwks_cache.get(uri)
        if cached is not None:
            expires_at, fetched_at, payload = cached
            if not force_refresh and expires_at > now:
                return payload
            if force_refresh and now - fetched_at < _JWKS_FORCE_REFRESH_MIN_INTERVAL_SECONDS:
                return payload

        retry = _jwks_retry_after.get(uri)
        if retry is not None and retry[0] > now:
            if force_refresh and cached is not None:
                return cached[2]
            raise OIDCError(retry[1], code=retry[2])

        flight = _jwks_inflight.get(uri)
        if flight is None:
            flight = _JWKSFlight(event=threading.Event())
            _jwks_inflight[uri] = flight
            leader = True

    if not leader:
        if not flight.event.wait(settings.oidc_http_timeout_seconds + 1.0):
            raise OIDCError("The identity provider signing keys could not be refreshed.", code="provider_unavailable")
        if flight.error is not None:
            message, code = flight.error
            raise OIDCError(message, code=code)
        if flight.result is None:
            raise OIDCError("The identity provider signing keys could not be refreshed.", code="provider_unavailable")
        return flight.result

    try:
        payload = _request_json(uri, settings, headers={"Accept": "application/json"})
    except OIDCError as exc:
        _finish_jwks_flight(uri, flight, error=(exc.public_message, exc.code))
        raise
    except Exception as exc:  # noqa: BLE001
        log_safe_exception(logger, "oidc_jwks_refresh_failed", exc)
        public_error = OIDCError(
            "The identity provider signing keys could not be refreshed.",
            code="provider_unavailable",
        )
        _finish_jwks_flight(uri, flight, error=(public_error.public_message, public_error.code))
        raise public_error from exc

    finished_at = time.monotonic()
    with _jwks_lock:
        _jwks_cache[uri] = (
            finished_at + settings.oidc_jwks_cache_seconds,
            finished_at,
            payload,
        )
        _jwks_retry_after.pop(uri, None)
        flight.result = payload
        _jwks_inflight.pop(uri, None)
        flight.event.set()
    return payload


def _finish_jwks_flight(uri: str, flight: _JWKSFlight, *, error: tuple[str, str]) -> None:
    with _jwks_lock:
        flight.error = error
        _jwks_retry_after[uri] = (
            time.monotonic() + _JWKS_FAILURE_BACKOFF_SECONDS,
            error[0],
            error[1],
        )
        _jwks_inflight.pop(uri, None)
        flight.event.set()


def _identity_from_claims(claims: dict[str, Any], settings: Settings) -> OIDCIdentity:
    subject = claims.get("sub")
    email_claim = claims.get(settings.oidc_email_claim)
    if (
        not isinstance(subject, str)
        or not subject
        or len(subject) > 4096
        or subject != subject.strip()
        or any(ord(character) < 32 or ord(character) == 127 for character in subject)
    ):
        raise OIDCError("The identity provider subject is invalid.", code="invalid_subject")
    email: str | None = None
    email_error_code: str | None = None
    if not isinstance(email_claim, str):
        email_error_code = "missing_email"
    email_verified = claims.get("email_verified")
    if email_error_code is None and email_verified is not True and (
        settings.oidc_require_email_verified or "email_verified" in claims
    ):
        email_error_code = "email_not_verified"
    if email_error_code is None:
        try:
            email = str(_EMAIL_ADAPTER.validate_python(email_claim)).lower()
        except ValidationError:
            email_error_code = "invalid_email"

    allowed_domains = {
        domain.strip().lower().lstrip("@")
        for domain in settings.oidc_allowed_email_domains.split(",")
        if domain.strip()
    }
    email_domain = email.rsplit("@", 1)[-1] if email is not None else None
    if email_error_code is None and allowed_domains and email_domain not in allowed_domains:
        email = None
        email_error_code = "domain_not_allowed"
    return OIDCIdentity(
        issuer=str(settings.oidc_issuer),
        subject=subject,
        email=email,
        claims=claims,
        email_error_code=email_error_code,
    )


def _request_json(
    url: str,
    settings: Settings,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    request = URLRequest(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    try:
        with _http_opener.open(request, timeout=settings.oidc_http_timeout_seconds) as response:
            declared_length = response.headers.get("Content-Length")
            if declared_length:
                try:
                    if int(declared_length) > settings.oidc_max_response_bytes:
                        raise OIDCError("The identity provider response was too large.", code="provider_response_too_large")
                except ValueError:
                    raise OIDCError("The identity provider returned an invalid response length.", code="provider_error")
            raw = response.read(settings.oidc_max_response_bytes + 1)
    except HTTPError as exc:
        logger.warning("oidc_provider_http_error status=%s", exc.code)
        if exc.code == 429 or 500 <= exc.code <= 599:
            raise OIDCError(
                "The identity provider is temporarily unavailable.",
                code="provider_unavailable",
            ) from exc
        raise OIDCError("The identity provider rejected the request.", code="provider_rejected") from exc
    except (URLError, TimeoutError, OSError) as exc:
        logger.warning("oidc_provider_unavailable error_type=%s", type(exc).__name__)
        raise OIDCError("The identity provider is temporarily unavailable.", code="provider_unavailable") from exc
    if len(raw) > settings.oidc_max_response_bytes:
        raise OIDCError("The identity provider response was too large.", code="provider_response_too_large")
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OIDCError("The identity provider returned an invalid JSON response.", code="provider_error") from exc
    if not isinstance(payload, dict):
        raise OIDCError("The identity provider returned an invalid response object.", code="provider_error")
    return payload


def _require_enabled(settings: Settings) -> None:
    if not settings.oidc_enabled:
        raise OIDCError("Single sign-on is not enabled.", code="disabled")


def _state_key(state: str) -> str:
    return "oidc:state:" + hashlib.sha256(state.encode("utf-8")).hexdigest()


def _base64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")
