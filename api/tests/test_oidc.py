from __future__ import annotations

import base64
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from app import metrics
from app.config import Settings
from app.services import oidc
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm


class _Redis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def set(self, key: str, value: str, *, ex: int, nx: bool):
        assert ex >= 60
        assert nx is True
        if key in self.values:
            return False
        self.values[key] = value
        return True

    def getdel(self, key: str):
        return self.values.pop(key, None)


def _settings(**overrides) -> Settings:
    values = {
        "oidc_enabled": True,
        "oidc_issuer": "https://id.example.com/tenant",
        "oidc_authorization_endpoint": "https://id.example.com/authorize",
        "oidc_token_endpoint": "https://id.example.com/token",
        "oidc_jwks_uri": "https://id.example.com/keys",
        "oidc_client_id": "share-sentinel",
        "oidc_client_secret": "s" * 32,
        "oidc_redirect_uri": "https://sentinel.example.com/api/auth/oidc/callback",
        "oidc_allowed_email_domains": "example.com",
        "api_root_path": "/api",
        "cors_origins": "https://sentinel.example.com",
    }
    values.update(overrides)
    return Settings(**values)


def test_oidc_settings_fail_closed_when_incomplete_or_insecure() -> None:
    with pytest.raises(ValueError, match="required settings are missing"):
        Settings(oidc_enabled=True)

    with pytest.raises(ValueError, match="must use HTTPS in production"):
        _settings(
            app_env="production",
            jwt_secret="j" * 64,
            token_pepper="p" * 64,
            auth_cookie_secure=True,
            trusted_proxy_cidrs="10.0.0.0/8",
            trusted_hosts="sentinel.example.com",
            oidc_token_endpoint="http://id.example.com/token",
        )

    with pytest.raises(ValueError, match="allowed_email_domains"):
        _settings(oidc_auto_provision=True, oidc_allowed_email_domains="")

    with pytest.raises(ValueError, match="allowed_email_domains"):
        _settings(oidc_allow_email_linking=True, oidc_allowed_email_domains="")

    with pytest.raises(ValueError, match="require_email_verified"):
        _settings(oidc_allow_email_linking=True, oidc_require_email_verified=False)


def test_oidc_settings_require_standard_verified_email_and_exact_same_origin_callback() -> None:
    with pytest.raises(ValueError, match="standard OIDC email claim"):
        _settings(oidc_email_claim="preferred_username")

    with pytest.raises(ValueError, match="well-formed"):
        _settings(oidc_token_endpoint="https://id.example.com:invalid/token")

    with pytest.raises(ValueError, match="exact callback path"):
        _settings(oidc_redirect_uri="https://sentinel.example.com/api/auth/callback")

    with pytest.raises(ValueError, match="share an origin"):
        _settings(oidc_redirect_uri="https://api.example.com/api/auth/oidc/callback")

    with pytest.raises(ValueError, match="share an origin"):
        _settings(cors_origins="https://operator@sentinel.example.com")

    with pytest.raises(ValueError, match="oidc_scopes must include: email"):
        _settings(oidc_scopes="openid profile")


@pytest.mark.parametrize(
    "invalid_domains",
    [
        "example.com/path",
        "*.example.com",
        "example..com",
        ".example.com",
        "example.com.",
        "-example.com",
        "example-.com",
        "example .com",
        "example.com:443",
        "@example.com",
        "example_com",
        "example.com,",
    ],
)
def test_oidc_email_domain_allowlist_rejects_noncanonical_entries(invalid_domains: str) -> None:
    with pytest.raises(ValueError, match="oidc_allowed_email_domains"):
        _settings(oidc_allowed_email_domains=invalid_domains)


def test_oidc_email_domain_allowlist_is_normalized_and_supports_subdomains() -> None:
    settings = _settings(oidc_allowed_email_domains="EXAMPLE.COM,login.corp.example")

    assert settings.oidc_allowed_email_domains == "example.com,login.corp.example"


def test_authorization_state_is_pkce_bound_one_time_and_browser_bound() -> None:
    redis_client = _Redis()
    settings = _settings()

    authorization_url, correlation = oidc.create_authorization_request(
        redis_client,
        settings,
        "/projects/example?tab=findings",
    )
    query = parse_qs(urlsplit(authorization_url).query)

    assert query["response_type"] == ["code"]
    assert query["scope"] == ["openid profile email"]
    assert query["code_challenge_method"] == ["S256"]
    assert "code_challenge" in query
    state = query["state"][0]
    consumed = oidc.consume_authorization_state(
        redis_client,
        settings,
        state=state,
        correlation=correlation,
    )
    assert consumed.next_path == "/projects/example?tab=findings"
    assert consumed.nonce == query["nonce"][0]

    with pytest.raises(oidc.OIDCError) as replay:
        oidc.consume_authorization_state(redis_client, settings, state=state, correlation=correlation)
    assert replay.value.code == "expired_state"


def test_oidc_state_rejects_open_redirect_and_wrong_browser() -> None:
    redis_client = _Redis()
    settings = _settings()
    authorization_url, _correlation = oidc.create_authorization_request(redis_client, settings, "//evil.example")
    state = parse_qs(urlsplit(authorization_url).query)["state"][0]

    with pytest.raises(oidc.OIDCError) as mismatch:
        oidc.consume_authorization_state(redis_client, settings, state=state, correlation="wrong-browser")
    assert mismatch.value.code == "browser_mismatch"

    for unsafe_next in ("/\\evil.example/path", "//evil.example/path", "https://evil.example/path"):
        assert oidc.normalize_next_path(unsafe_next) == "/projects"


def test_id_token_requires_trusted_signature_audience_issuer_and_nonce(monkeypatch) -> None:
    settings = _settings()
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk["kid"] = "signing-key"
    monkeypatch.setattr(oidc, "_request_json", lambda *_args, **_kwargs: {"keys": [jwk]})
    oidc._jwks_cache.clear()
    now = int(time.time())
    token = jwt.encode(
        {
            "iss": settings.oidc_issuer,
            "sub": "subject-1",
            "aud": settings.oidc_client_id,
            "iat": now,
            "exp": now + 300,
            "nonce": "expected-nonce",
            "email": "Analyst@Example.com",
            "email_verified": True,
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "signing-key"},
    )

    claims = oidc._validate_id_token(token, nonce="expected-nonce", settings=settings)
    identity = oidc._identity_from_claims(claims, settings)

    assert identity.subject == "subject-1"
    assert identity.email == "analyst@example.com"
    with pytest.raises(oidc.OIDCError) as invalid_nonce:
        oidc._validate_id_token(token, nonce="different-nonce", settings=settings)
    assert invalid_nonce.value.code == "invalid_nonce"


def test_id_token_requires_matching_authorized_party_for_multiple_audiences(monkeypatch) -> None:
    settings = _settings()
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk["kid"] = "signing-key"
    monkeypatch.setattr(oidc, "_request_json", lambda *_args, **_kwargs: {"keys": [jwk]})
    oidc._jwks_cache.clear()
    now = int(time.time())
    token = jwt.encode(
        {
            "iss": settings.oidc_issuer,
            "sub": "subject-1",
            "aud": [settings.oidc_client_id, "another-client"],
            "azp": "another-client",
            "iat": now,
            "exp": now + 300,
            "nonce": "expected-nonce",
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "signing-key"},
    )

    with pytest.raises(oidc.OIDCError) as invalid_party:
        oidc._validate_id_token(token, nonce="expected-nonce", settings=settings)
    assert invalid_party.value.code == "invalid_authorized_party"


def test_id_token_without_kid_uses_one_unambiguous_compatible_key(monkeypatch) -> None:
    settings = _settings()
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    monkeypatch.setattr(oidc, "_request_json", lambda *_args, **_kwargs: {"keys": [jwk]})
    oidc._jwks_cache.clear()
    now = int(time.time())
    token = jwt.encode(
        {
            "iss": settings.oidc_issuer,
            "sub": "subject-1",
            "aud": settings.oidc_client_id,
            "iat": now,
            "exp": now + 300,
            "nonce": "expected-nonce",
        },
        private_key,
        algorithm="RS256",
    )

    claims = oidc._validate_id_token(token, nonce="expected-nonce", settings=settings)

    assert claims["sub"] == "subject-1"


def test_id_token_without_kid_rejects_ambiguous_compatible_keys(monkeypatch) -> None:
    settings = _settings()
    signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    keys = [
        json.loads(RSAAlgorithm.to_jwk(signing_key.public_key())),
        json.loads(RSAAlgorithm.to_jwk(other_key.public_key())),
    ]
    monkeypatch.setattr(oidc, "_request_json", lambda *_args, **_kwargs: {"keys": keys})
    oidc._jwks_cache.clear()
    now = int(time.time())
    token = jwt.encode(
        {
            "iss": settings.oidc_issuer,
            "sub": "subject-1",
            "aud": settings.oidc_client_id,
            "iat": now,
            "exp": now + 300,
            "nonce": "expected-nonce",
        },
        signing_key,
        algorithm="RS256",
    )

    with pytest.raises(oidc.OIDCError) as ambiguous:
        oidc._validate_id_token(token, nonce="expected-nonce", settings=settings)

    assert ambiguous.value.code == "ambiguous_signing_key"


@pytest.mark.parametrize(
    ("claim", "value"),
    [
        ("aud", "other-client"),
        ("iss", "https://other.example.com"),
        ("exp", 1),
    ],
)
def test_id_token_rejects_invalid_trust_claims(monkeypatch, claim: str, value) -> None:
    settings = _settings()
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    jwk["kid"] = "signing-key"
    monkeypatch.setattr(oidc, "_request_json", lambda *_args, **_kwargs: {"keys": [jwk]})
    oidc._jwks_cache.clear()
    now = int(time.time())
    claims = {
        "iss": settings.oidc_issuer,
        "sub": "subject-1",
        "aud": settings.oidc_client_id,
        "iat": now,
        "exp": now + 300,
        "nonce": "expected-nonce",
    }
    claims[claim] = value
    token = jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": "signing-key"})

    with pytest.raises(oidc.OIDCError) as invalid:
        oidc._validate_id_token(token, nonce="expected-nonce", settings=settings)
    assert invalid.value.code == "invalid_id_token"


def test_id_token_rejects_signature_from_unpublished_key(monkeypatch) -> None:
    settings = _settings()
    published_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(RSAAlgorithm.to_jwk(published_key.public_key()))
    jwk["kid"] = "signing-key"
    monkeypatch.setattr(oidc, "_request_json", lambda *_args, **_kwargs: {"keys": [jwk]})
    oidc._jwks_cache.clear()
    now = int(time.time())
    token = jwt.encode(
        {
            "iss": settings.oidc_issuer,
            "sub": "subject-1",
            "aud": settings.oidc_client_id,
            "iat": now,
            "exp": now + 300,
            "nonce": "expected-nonce",
        },
        signing_key,
        algorithm="RS256",
        headers={"kid": "signing-key"},
    )

    with pytest.raises(oidc.OIDCError) as invalid:
        oidc._validate_id_token(token, nonce="expected-nonce", settings=settings)
    assert invalid.value.code == "invalid_id_token"


def test_identity_claims_reject_unverified_and_unapproved_domains() -> None:
    settings = _settings()
    base = {
        "iss": settings.oidc_issuer,
        "sub": "subject-1",
        "email": "user@example.com",
    }
    unverified = oidc._identity_from_claims({**base, "email_verified": False}, settings)
    assert unverified.email is None
    assert unverified.email_error_code == "email_not_verified"

    domain = oidc._identity_from_claims(
        {**base, "email": "user@outside.example", "email_verified": True},
        settings,
    )
    assert domain.email is None
    assert domain.email_error_code == "domain_not_allowed"

    missing_verification = oidc._identity_from_claims(base, settings)
    assert missing_verification.email_error_code == "email_not_verified"

    compatible_settings = _settings(oidc_require_email_verified=False)
    assert oidc._identity_from_claims(base, compatible_settings).email == "user@example.com"


def test_external_identity_keys_do_not_expose_provider_subjects() -> None:
    assert len(oidc.identity_key("https://issuer.example", "opaque-user")) == 64
    assert len(oidc.issuer_key("https://issuer.example")) == 64
    assert "opaque-user" not in oidc.identity_key("https://issuer.example", "opaque-user")


@pytest.mark.parametrize("subject", ["x\x00y", "x\ny", " subject", "subject "])
def test_provider_subject_rejects_values_postgres_or_admin_recovery_cannot_store(subject: str) -> None:
    with pytest.raises(oidc.OIDCError) as invalid:
        oidc._identity_from_claims(
            {
                "sub": subject,
                "email": "user@example.com",
                "email_verified": True,
            },
            _settings(),
        )

    assert invalid.value.code == "invalid_subject"


def test_client_secret_basic_is_form_encoded_once_and_not_sent_in_body(monkeypatch) -> None:
    settings = _settings(oidc_client_id="client id+", oidc_client_secret="secret /+value-123456")
    captured: dict[str, object] = {}

    def request_json(_url, _settings, *, data=None, headers=None):
        captured.update(data=data, headers=headers)
        return {"id_token": "token"}

    monkeypatch.setattr(oidc, "_request_json", request_json)
    monkeypatch.setattr(oidc, "_validate_id_token", lambda *_args, **_kwargs: {"sub": "subject"})
    monkeypatch.setattr(
        oidc,
        "_identity_from_claims",
        lambda *_args, **_kwargs: oidc.OIDCIdentity("issuer", "subject", "user@example.com", {}),
    )

    oidc.exchange_code(settings, code="code", verifier="verifier", nonce="nonce")

    expected = base64.b64encode(b"client+id%2B:secret+%2F%2Bvalue-123456").decode("ascii")
    assert captured["headers"]["Authorization"] == f"Basic {expected}"
    assert b"client_secret" not in captured["data"]


def test_token_exchange_bulkhead_sheds_an_outage_burst_without_blocking(monkeypatch) -> None:
    settings = _settings(oidc_token_exchange_max_concurrent=1)
    started = threading.Event()
    release = threading.Event()
    identity = oidc.OIDCIdentity("issuer", "subject", "user@example.com", {})
    metrics.reset_for_tests()
    oidc._token_exchange_retry_after.clear()

    def blocked_exchange(*_args, **_kwargs):
        started.set()
        assert release.wait(timeout=2)
        return identity

    monkeypatch.setattr(oidc, "_exchange_code_with_provider", blocked_exchange)
    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(oidc.exchange_code, settings, code="one", verifier="verifier", nonce="nonce")
        assert started.wait(timeout=1)
        with pytest.raises(oidc.OIDCError) as busy:
            oidc.exchange_code(settings, code="two", verifier="verifier", nonce="nonce")
        assert busy.value.code == "provider_busy"
        assert busy.value.retry_after_seconds == settings.oidc_token_failure_backoff_seconds
        release.set()
        assert first.result(timeout=2) == identity

    rendered = metrics.render_prometheus()
    assert 'share_sentinel_oidc_token_exchanges_total{outcome="busy"} 1' in rendered
    assert "share_sentinel_oidc_token_exchanges_inflight 0" in rendered


def test_token_exchange_provider_failure_opens_short_backoff(monkeypatch) -> None:
    settings = _settings(oidc_token_failure_backoff_seconds=10)
    oidc._token_exchange_retry_after.clear()
    calls = 0

    def unavailable(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise oidc.OIDCError("provider down", code="provider_unavailable")

    monkeypatch.setattr(oidc, "_exchange_code_with_provider", unavailable)
    with pytest.raises(oidc.OIDCError) as first:
        oidc.exchange_code(settings, code="one", verifier="verifier", nonce="nonce")
    with pytest.raises(oidc.OIDCError) as second:
        oidc.exchange_code(settings, code="two", verifier="verifier", nonce="nonce")

    assert first.value.code == second.value.code == "provider_unavailable"
    assert second.value.retry_after_seconds is not None
    assert calls == 1
    oidc._token_exchange_retry_after.clear()


def test_jwks_cold_refresh_is_single_flight_without_network_under_global_lock(monkeypatch) -> None:
    settings = _settings()
    oidc._jwks_cache.clear()
    oidc._jwks_inflight.clear()
    oidc._jwks_retry_after.clear()
    calls = 0

    def request_json(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        acquired = oidc._jwks_lock.acquire(timeout=0.1)
        assert acquired is True
        oidc._jwks_lock.release()
        time.sleep(0.05)
        return {"keys": [{"kid": "one"}]}

    monkeypatch.setattr(oidc, "_request_json", request_json)
    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(lambda _: oidc._load_jwks(settings, force_refresh=False), range(8)))

    assert calls == 1
    assert all(result == {"keys": [{"kid": "one"}]} for result in results)


def test_jwks_failure_backoff_prevents_refresh_stampede(monkeypatch) -> None:
    settings = _settings()
    oidc._jwks_cache.clear()
    oidc._jwks_inflight.clear()
    oidc._jwks_retry_after.clear()
    calls = 0

    def request_json(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise oidc.OIDCError("provider down", code="provider_unavailable")

    monkeypatch.setattr(oidc, "_request_json", request_json)
    for _ in range(2):
        with pytest.raises(oidc.OIDCError) as unavailable:
            oidc._load_jwks(settings, force_refresh=False)
        assert unavailable.value.code == "provider_unavailable"

    assert calls == 1


def test_provider_http_client_rejects_redirects_and_oversized_declared_responses(monkeypatch) -> None:
    settings = _settings(oidc_max_response_bytes=4096)

    class RedirectingOpener:
        def open(self, request, timeout):
            raise HTTPError(request.full_url, 302, "Found", {}, None)

    monkeypatch.setattr(oidc, "_http_opener", RedirectingOpener())
    with pytest.raises(oidc.OIDCError) as redirect:
        oidc._request_json(str(settings.oidc_jwks_uri), settings)
    assert redirect.value.code == "provider_rejected"

    class OversizedResponse:
        headers = {"Content-Length": "4097"}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _limit):
            raise AssertionError("oversized declared response must not be read")

    class OversizedOpener:
        def open(self, _request, timeout):
            return OversizedResponse()

    monkeypatch.setattr(oidc, "_http_opener", OversizedOpener())
    with pytest.raises(oidc.OIDCError) as oversized:
        oidc._request_json(str(settings.oidc_jwks_uri), settings)
    assert oversized.value.code == "provider_response_too_large"
