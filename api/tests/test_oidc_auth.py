import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from app.enums import UITheme
from app.models import ExternalIdentity, User
from app.routers import auth
from app.services.oidc import OIDCError, OIDCIdentity, identity_key, issuer_key
from sqlalchemy.exc import IntegrityError, OperationalError
from starlette.requests import Request


class _Result:
    def __init__(self, row):
        self.row = row

    def scalar_one_or_none(self):
        return self.row


class _Db:
    def __init__(self, rows=None, get_map=None):
        self.rows = list(rows or [])
        self.get_map = dict(get_map or {})
        self.added = []
        self.rollback_count = 0
        self.commit_count = 0

    def execute(self, _statement):
        if not self.rows:
            raise AssertionError("unexpected execute")
        return _Result(self.rows.pop(0))

    def get(self, model, key):
        return self.get_map.get((model, key))

    def add(self, value):
        self.added.append(value)

    def flush(self):
        for value in self.added:
            if getattr(value, "id", None) is None:
                value.id = uuid.uuid4()
            if isinstance(value, User) and getattr(value, "ui_theme", None) is None:
                value.ui_theme = UITheme.SYSTEM
            if isinstance(value, ExternalIdentity) and getattr(value, "created_at", None) is None:
                value.created_at = datetime.now(tz=UTC)

    def rollback(self):
        self.rollback_count += 1

    def commit(self):
        self.commit_count += 1


def _identity() -> OIDCIdentity:
    return OIDCIdentity(
        issuer="https://id.example.com/tenant",
        subject="subject-1",
        email="analyst@example.com",
        claims={},
    )


def _request(path: str = "/auth/oidc/start", *, cookie: str | None = None) -> Request:
    headers = [(b"cookie", cookie.encode("utf-8"))] if cookie else []
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": path,
            "headers": headers,
            "query_string": b"",
            "client": ("127.0.0.1", 5000),
            "scheme": "https",
            "server": ("sentinel.example.com", 443),
        }
    )


def _start_settings():
    return SimpleNamespace(
        oidc_enabled=True,
        auth_oidc_state_cookie_name="share_sentinel_oidc_state",
        auth_cookie_domain=None,
        auth_cookie_path="/",
        auth_cookie_secure=True,
        oidc_state_ttl_seconds=600,
        oidc_start_rate_limit=300,
        oidc_start_rate_window_seconds=60,
    )


def test_sysadmin_security_settings_identify_the_current_oidc_issuer(monkeypatch) -> None:
    monkeypatch.setattr(
        auth,
        "get_settings",
        lambda: SimpleNamespace(
            allow_self_registration=False,
            auth_require_csrf=True,
            auth_cookie_secure=True,
            allow_never_expiring_api_tokens=False,
            password_min_length=12,
            password_require_lowercase=True,
            password_require_uppercase=True,
            password_require_number=True,
            password_require_special=False,
            auth_login_max_attempts=8,
            auth_login_window_seconds=300,
            auth_login_lockout_seconds=900,
            default_api_token_expiry_days=90,
            oidc_enabled=True,
            oidc_display_name="Company SSO",
            oidc_issuer="https://id.example.com/tenant",
            oidc_allow_email_linking=False,
            oidc_auto_provision=False,
        ),
    )

    result = auth.security_settings(SimpleNamespace())

    assert result.sso_enabled is True
    assert result.sso_issuer == "https://id.example.com/tenant"


def test_oidc_start_sets_browser_bound_cookie_and_safe_redirect(monkeypatch) -> None:
    monkeypatch.setattr(auth, "get_settings", _start_settings)
    monkeypatch.setattr(auth.rate_limiter, "check", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        auth,
        "create_authorization_request",
        lambda _redis, _settings, next_path: (f"https://id.example.com/authorize?next={next_path}", "correlation"),
    )

    response = auth.oidc_start(_request(), next_path="/\\evil.example")

    assert response.status_code == 303
    assert response.headers["location"] == "https://id.example.com/authorize?next=/projects"
    state_cookie = response.headers["set-cookie"]
    assert "share_sentinel_oidc_state=correlation" in state_cookie
    assert "HttpOnly" in state_cookie
    assert "SameSite=lax" in state_cookie
    assert "Secure" in state_cookie


def test_oidc_start_redirects_provider_state_failures_to_actionable_login_error(monkeypatch) -> None:
    monkeypatch.setattr(auth, "get_settings", _start_settings)
    monkeypatch.setattr(auth.rate_limiter, "check", lambda *_args, **_kwargs: None)

    def fail_state(*_args, **_kwargs):
        raise OIDCError("state unavailable", code="state_unavailable")

    monkeypatch.setattr(auth, "create_authorization_request", fail_state)

    response = auth.oidc_start(_request(), next_path="/findings")
    query = parse_qs(urlsplit(response.headers["location"]).query)

    assert response.status_code == 303
    assert urlsplit(response.headers["location"]).path == "/"
    assert query == {"oidc_error": ["state_unavailable"], "next": ["/findings"]}


def test_existing_external_subject_remains_bound_even_if_email_claim_changes(monkeypatch) -> None:
    identity = _identity()
    user = SimpleNamespace(id=uuid.uuid4(), email="original@example.com")
    external = SimpleNamespace(
        user_id=user.id,
        identity_key=identity_key(identity.issuer, identity.subject),
        issuer_key=issuer_key(identity.issuer),
    )
    db = _Db(rows=[external, user])
    monkeypatch.setattr(auth, "get_settings", lambda: SimpleNamespace())

    resolved_user, resolved_external, resolution_mode = auth._resolve_oidc_user(db, identity)

    assert resolved_user is user
    assert resolved_external is external
    assert resolution_mode == "existing_binding"
    assert db.added == []


def test_existing_external_subject_does_not_depend_on_mutable_email_policy(monkeypatch) -> None:
    identity = OIDCIdentity(
        issuer="https://id.example.com/tenant",
        subject="subject-1",
        email=None,
        claims={},
        email_error_code="domain_not_allowed",
    )
    user = SimpleNamespace(id=uuid.uuid4(), email="original@example.com")
    external = SimpleNamespace(
        user_id=user.id,
        identity_key=identity_key(identity.issuer, identity.subject),
        issuer_key=issuer_key(identity.issuer),
    )
    db = _Db(rows=[external, user])
    monkeypatch.setattr(auth, "get_settings", lambda: SimpleNamespace())

    resolved_user, resolved_external, mode = auth._resolve_oidc_user(db, identity)

    assert resolved_user is user
    assert resolved_external is external
    assert mode == "existing_binding"


def test_automatic_identity_path_enforces_email_policy_after_subject_lookup(monkeypatch) -> None:
    identity = OIDCIdentity(
        issuer="https://id.example.com/tenant",
        subject="subject-1",
        email=None,
        claims={},
        email_error_code="email_not_verified",
    )
    db = _Db(rows=[None])
    monkeypatch.setattr(
        auth,
        "get_settings",
        lambda: SimpleNamespace(oidc_allow_email_linking=True, oidc_auto_provision=True),
    )

    with pytest.raises(OIDCError) as blocked:
        auth._resolve_oidc_user(db, identity)

    assert blocked.value.code == "email_not_verified"


def test_oidc_auto_provision_creates_non_admin_approved_user_and_link(monkeypatch) -> None:
    identity = _identity()
    db = _Db(rows=[None, None])
    monkeypatch.setattr(
        auth,
        "get_settings",
        lambda: SimpleNamespace(oidc_allow_email_linking=True, oidc_auto_provision=True),
    )
    monkeypatch.setattr(auth, "hash_password", lambda _password: "unusable-random-password-hash")
    monkeypatch.setattr(auth, "random_token", lambda _length: "unrecoverable-random-password")

    user, external, resolution_mode = auth._resolve_oidc_user(db, identity)

    assert user.email == "analyst@example.com"
    assert user.is_sysadmin is False
    assert user.is_approved is True
    assert external.user_id == user.id
    assert external.identity_key == identity_key(identity.issuer, identity.subject)
    assert resolution_mode == "auto_provisioned"


def test_oidc_email_linking_policy_fails_before_mutating_existing_user(monkeypatch) -> None:
    identity = _identity()
    existing = SimpleNamespace(id=uuid.uuid4(), email=identity.email)
    db = _Db(rows=[None, existing])
    monkeypatch.setattr(
        auth,
        "get_settings",
        lambda: SimpleNamespace(oidc_allow_email_linking=False, oidc_auto_provision=False),
    )

    with pytest.raises(OIDCError) as blocked:
        auth._resolve_oidc_user(db, identity)

    assert blocked.value.code == "linking_disabled"
    assert db.added == []


def test_oidc_linking_policy_survives_concurrent_user_creation_race(monkeypatch) -> None:
    identity = _identity()
    existing = SimpleNamespace(id=uuid.uuid4(), email=identity.email)

    class RacingDb(_Db):
        def __init__(self):
            super().__init__(rows=[None, None, None, existing])
            self.first_flush = True

        def flush(self):
            if self.first_flush:
                self.first_flush = False
                raise IntegrityError("insert user", {}, Exception("duplicate"))
            super().flush()

    db = RacingDb()
    monkeypatch.setattr(
        auth,
        "get_settings",
        lambda: SimpleNamespace(oidc_allow_email_linking=False, oidc_auto_provision=True),
    )
    monkeypatch.setattr(auth, "hash_password", lambda _password: "unusable-random-password-hash")

    with pytest.raises(OIDCError) as blocked:
        auth._resolve_oidc_user(db, identity)

    assert blocked.value.code == "linking_disabled"
    assert db.rollback_count == 1


def test_oidc_concurrent_first_login_reuses_the_binding_that_won_the_race(monkeypatch) -> None:
    identity = _identity()
    user = SimpleNamespace(id=uuid.uuid4(), email=identity.email)
    external = SimpleNamespace(
        user_id=user.id,
        identity_key=identity_key(identity.issuer, identity.subject),
        issuer_key=issuer_key(identity.issuer),
    )

    class RacingDb(_Db):
        def __init__(self):
            super().__init__(rows=[None, None, external, user])
            self.first_flush = True

        def flush(self):
            if self.first_flush:
                self.first_flush = False
                raise IntegrityError("insert user", {}, Exception("duplicate"))
            super().flush()

    db = RacingDb()
    monkeypatch.setattr(
        auth,
        "get_settings",
        lambda: SimpleNamespace(oidc_allow_email_linking=False, oidc_auto_provision=True),
    )
    monkeypatch.setattr(auth, "hash_password", lambda _password: "unusable-random-password-hash")

    resolved_user, resolved_external, mode = auth._resolve_oidc_user(db, identity)

    assert resolved_user is user
    assert resolved_external is external
    assert mode == "existing_binding_after_race"


def _callback_settings():
    return SimpleNamespace(
        oidc_enabled=True,
        auth_oidc_state_cookie_name="share_sentinel_oidc_state",
        auth_cookie_domain=None,
        auth_cookie_path="/",
        refresh_token_days=14,
        oidc_callback_rate_limit=1200,
        oidc_callback_rate_window_seconds=60,
        oidc_callback_correlation_rate_limit=5,
        oidc_callback_correlation_rate_window_seconds=60,
    )


def test_oidc_callback_turns_unexpected_failure_into_bounded_login_redirect(monkeypatch) -> None:
    db = _Db()
    request = _request("/auth/oidc/callback")
    request.state.request_id = "request-123"
    monkeypatch.setattr(auth, "get_settings", _callback_settings)
    monkeypatch.setattr(auth.rate_limiter, "check", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        auth,
        "consume_authorization_state",
        lambda *_args, **_kwargs: SimpleNamespace(
            next_path="/projects/one",
            verifier="verifier",
            nonce="nonce",
            correlation="correlation",
        ),
    )
    monkeypatch.setattr(auth, "exchange_code", lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("secret detail")))
    audited: list[str] = []
    monkeypatch.setattr(auth, "_record_oidc_failure_best_effort", lambda _db, _request, code: audited.append(code))

    response = auth.oidc_callback(request, code="code", state_value="state", provider_error=None, db=db)

    query = parse_qs(urlsplit(response.headers["location"]).query)
    assert response.status_code == 303
    assert query["oidc_error"] == ["internal_error"]
    assert query["next"] == ["/projects/one"]
    assert "share_sentinel_oidc_state=" in response.headers["set-cookie"]
    assert "Max-Age=0" in response.headers["set-cookie"]
    assert db.rollback_count == 1
    assert audited == ["internal_error"]


def test_prestate_callback_throttle_preserves_browser_state_for_retry(monkeypatch) -> None:
    db = _Db()
    request = _request(
        "/auth/oidc/callback",
        cookie="share_sentinel_oidc_state=browser-correlation",
    )
    monkeypatch.setattr(auth, "get_settings", _callback_settings)

    def limited(*_args, **_kwargs):
        raise auth.HTTPException(
            status_code=429,
            detail="rate limit exceeded",
            headers={"Retry-After": "60"},
        )

    monkeypatch.setattr(auth.rate_limiter, "check", limited)
    monkeypatch.setattr(auth, "_record_oidc_failure_best_effort", lambda *_args, **_kwargs: None)

    response = auth.oidc_callback(request, code="code", state_value="state", provider_error=None, db=db)

    assert parse_qs(urlsplit(response.headers["location"]).query)["oidc_error"] == ["rate_limited"]
    assert response.headers["Retry-After"] == "60"
    assert "set-cookie" not in response.headers
    assert db.rollback_count == 0


def test_oidc_callback_classifies_database_failure(monkeypatch) -> None:
    db = _Db()
    request = _request("/auth/oidc/callback")
    monkeypatch.setattr(auth, "get_settings", _callback_settings)
    monkeypatch.setattr(auth.rate_limiter, "check", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        auth,
        "consume_authorization_state",
        lambda *_args, **_kwargs: SimpleNamespace(
            next_path="/projects",
            verifier="verifier",
            nonce="nonce",
            correlation="correlation",
        ),
    )
    monkeypatch.setattr(
        auth,
        "exchange_code",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OperationalError("select", {}, Exception("down"))),
    )
    monkeypatch.setattr(auth, "_record_oidc_failure_best_effort", lambda *_args, **_kwargs: None)

    response = auth.oidc_callback(request, code="code", state_value="state", provider_error=None, db=db)

    assert parse_qs(urlsplit(response.headers["location"]).query)["oidc_error"] == ["database_unavailable"]
    assert db.rollback_count == 1


def test_oidc_callback_issues_normal_session_only_after_identity_resolution(monkeypatch) -> None:
    db = _Db()
    request = _request("/auth/oidc/callback")
    user = SimpleNamespace(id=uuid.uuid4(), email="analyst@example.com", is_active=True, is_approved=True, session_version=3)
    external = SimpleNamespace(
        id=uuid.uuid4(),
        issuer_key="issuer-key",
        identity_key="identity-key",
        last_login_at=None,
    )
    cookie_calls: list[tuple[str, ...]] = []
    audit_calls: list[dict] = []
    monkeypatch.setattr(auth, "get_settings", _callback_settings)
    monkeypatch.setattr(auth.rate_limiter, "check", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        auth,
        "consume_authorization_state",
        lambda *_args, **_kwargs: SimpleNamespace(
            next_path="/projects/one",
            verifier="verifier",
            nonce="nonce",
            correlation="correlation",
        ),
    )
    monkeypatch.setattr(auth, "exchange_code", lambda *_args, **_kwargs: _identity())
    monkeypatch.setattr(auth, "_resolve_oidc_user", lambda *_args, **_kwargs: (user, external, "email_linked"))
    monkeypatch.setattr(auth, "random_token", lambda _length: "refresh-raw")
    monkeypatch.setattr(auth, "hash_external_token", lambda raw: f"hash:{raw}")
    monkeypatch.setattr(auth, "make_access_token", lambda *_args, **_kwargs: "access")
    monkeypatch.setattr(auth, "generate_csrf_token", lambda: "csrf")
    monkeypatch.setattr(auth, "set_auth_cookies", lambda _response, access, csrf: cookie_calls.append((access, csrf)))
    monkeypatch.setattr(auth, "set_refresh_cookie", lambda _response, refresh: cookie_calls.append((refresh,)))
    monkeypatch.setattr(auth, "write_audit_event", lambda *_args, **kwargs: audit_calls.append(kwargs))

    response = auth.oidc_callback(request, code="code", state_value="state", provider_error=None, db=db)

    assert response.status_code == 303
    assert response.headers["location"] == "/projects/one"
    assert cookie_calls == [("access", "csrf"), ("refresh-raw",)]
    assert audit_calls[-1]["action"] == "OIDC_LOGIN_SUCCESS"
    assert audit_calls[-1]["metadata"]["identity_linked"] is True
    assert audit_calls[-1]["metadata"]["resolution_mode"] == "email_linked"
    assert db.commit_count == 1


@pytest.mark.parametrize(
    ("resolution_mode", "expected_action"),
    [
        ("auto_provisioned", "OIDC_USER_AUTO_PROVISIONED"),
        ("email_linked", "OIDC_IDENTITY_LINKED_BY_EMAIL"),
    ],
)
def test_oidc_automatic_identity_mutations_have_distinct_audit_actions(
    monkeypatch,
    resolution_mode: str,
    expected_action: str,
) -> None:
    user = SimpleNamespace(id=uuid.uuid4(), email="analyst@example.com")
    external = SimpleNamespace(id=uuid.uuid4(), issuer_key="issuer-key", identity_key="identity-key")
    calls: list[dict] = []
    monkeypatch.setattr(auth, "write_audit_event", lambda *_args, **kwargs: calls.append(kwargs))

    auth._write_oidc_resolution_audit(
        _Db(),
        _request("/auth/oidc/callback"),
        user=user,
        external_identity=external,
        resolution_mode=resolution_mode,
    )

    assert calls[0]["action"] == expected_action
    assert calls[0]["metadata"]["resolution_mode"] == resolution_mode
