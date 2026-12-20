import uuid
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest
from app.enums import UITheme
from app.models import RefreshToken
from app.routers import auth as auth_router
from app.schemas import LoginIn
from starlette.requests import Request
from starlette.responses import Response


class _ExecuteResult:
    def __init__(self, row: Any | None):
        self._row = row

    def scalar_one_or_none(self):
        return self._row


@dataclass
class _FakeDb:
    execute_row: Any | None = None
    added: list[Any] = field(default_factory=list)
    commit_count: int = 0

    def execute(self, _statement):
        return _ExecuteResult(self.execute_row)

    def add(self, obj):
        self.added.append(obj)

    def flush(self):
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()

    def commit(self):
        self.commit_count += 1


def _request() -> Request:
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/auth/login",
        "headers": [],
        "query_string": b"",
        "client": ("127.0.0.1", 5000),
        "scheme": "http",
        "server": ("testserver", 80),
    }
    return Request(scope)


def test_login_sets_session_and_refresh_cookies(monkeypatch) -> None:
    user = SimpleNamespace(
        id=uuid.uuid4(),
        email="user@example.com",
        password_hash="stored-hash",
        session_version=4,
        is_active=True,
        is_sysadmin=False,
        is_approved=True,
        approved_at=None,
        approved_by_user_id=None,
        ui_theme=UITheme.SYSTEM,
    )
    fake_db = _FakeDb(execute_row=user)
    auth_cookie_calls: list[tuple[str, str]] = []
    refresh_cookie_calls: list[str] = []
    access_token_calls: list[tuple[str, int | None, str | None]] = []

    monkeypatch.setattr(auth_router, "check_login_throttle", lambda *_args, **_kwargs: SimpleNamespace(blocked=False, retry_after_seconds=None))
    monkeypatch.setattr(auth_router.rate_limiter, "check", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(auth_router, "verify_password", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(auth_router, "clear_login_failures", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        auth_router,
        "make_access_token",
        lambda subject, session_version=None, session_id=None: access_token_calls.append((subject, session_version, session_id))
        or "access-token",
    )
    monkeypatch.setattr(auth_router, "generate_csrf_token", lambda: "csrf-token")
    monkeypatch.setattr(auth_router, "random_token", lambda *_args, **_kwargs: "refresh-token")
    monkeypatch.setattr(auth_router, "hash_external_token", lambda value: f"hash:{value}")
    monkeypatch.setattr(auth_router, "get_settings", lambda: SimpleNamespace(refresh_token_days=14))
    monkeypatch.setattr(auth_router, "write_audit_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(auth_router, "set_auth_cookies", lambda _response, access, csrf: auth_cookie_calls.append((access, csrf)))
    monkeypatch.setattr(auth_router, "set_refresh_cookie", lambda _response, refresh: refresh_cookie_calls.append(refresh))

    result = auth_router.login(LoginIn(email="User@Example.com", password="secret"), _request(), Response(), fake_db)

    assert result.user.email == "user@example.com"
    assert "access_token" not in result.model_dump()
    assert "refresh_token" not in result.model_dump()
    assert "csrf_token" not in result.model_dump()
    assert fake_db.commit_count == 1
    assert len(fake_db.added) == 1
    assert isinstance(fake_db.added[0], RefreshToken)
    assert auth_cookie_calls == [("access-token", "csrf-token")]
    assert refresh_cookie_calls == ["refresh-token"]
    assert access_token_calls == [(str(user.id), 4, str(fake_db.added[0].id))]


def test_login_returns_generic_error_for_unapproved_user(monkeypatch) -> None:
    user = SimpleNamespace(
        id=uuid.uuid4(),
        email="user@example.com",
        password_hash="stored-hash",
        session_version=1,
        is_active=True,
        is_sysadmin=False,
        is_approved=False,
        approved_at=None,
        approved_by_user_id=None,
        ui_theme=UITheme.SYSTEM,
    )
    fake_db = _FakeDb(execute_row=user)
    recorded_failures: list[tuple[str, str]] = []

    monkeypatch.setattr(auth_router, "check_login_throttle", lambda *_args, **_kwargs: SimpleNamespace(blocked=False, retry_after_seconds=None))
    monkeypatch.setattr(auth_router.rate_limiter, "check", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(auth_router, "verify_password", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(auth_router, "record_login_failure", lambda email, client_ip: recorded_failures.append((email, client_ip)))
    monkeypatch.setattr(auth_router, "write_audit_event", lambda *_args, **_kwargs: None)

    with pytest.raises(auth_router.HTTPException) as exc:
        auth_router.login(LoginIn(email="User@Example.com", password="secret"), _request(), Response(), fake_db)

    assert exc.value.status_code == 401
    assert exc.value.detail == "invalid credentials"
    assert recorded_failures == [("user@example.com", "127.0.0.1")]
    assert fake_db.commit_count == 1


@pytest.mark.parametrize("needs_rehash", [False, True])
def test_login_rehashes_only_an_authenticated_active_approved_user(monkeypatch, needs_rehash) -> None:
    user = SimpleNamespace(
        id=uuid.uuid4(), email="user@example.com", password_hash="old-encoded-hash",
        session_version=8, is_active=True, is_sysadmin=False, is_approved=True,
        approved_at=None, approved_by_user_id=None, ui_theme=UITheme.SYSTEM,
    )
    fake_db = _FakeDb(execute_row=user)
    events = []
    monkeypatch.setattr(auth_router, "check_login_throttle", lambda *_a, **_kw: SimpleNamespace(blocked=False, retry_after_seconds=None))
    monkeypatch.setattr(auth_router.rate_limiter, "check", lambda *_a, **_kw: None)
    monkeypatch.setattr(auth_router, "verify_password", lambda password, encoded: events.append(("verify", encoded)) or True)
    monkeypatch.setattr(auth_router, "password_needs_rehash", lambda encoded: events.append(("check", encoded)) or needs_rehash)
    monkeypatch.setattr(auth_router, "hash_password", lambda password: events.append(("hash", password)) or "new-encoded-hash")
    monkeypatch.setattr(auth_router, "clear_login_failures", lambda *_a, **_kw: None)
    monkeypatch.setattr(auth_router, "write_audit_event", lambda *_a, **_kw: None)
    monkeypatch.setattr(auth_router, "make_access_token", lambda *_a, **_kw: "access")
    monkeypatch.setattr(auth_router, "set_auth_cookies", lambda *_a, **_kw: None)
    monkeypatch.setattr(auth_router, "set_refresh_cookie", lambda *_a, **_kw: None)

    auth_router.login(LoginIn(email=user.email, password="SyntheticPassword123!"), _request(), Response(), fake_db)

    assert events[:2] == [("verify", "old-encoded-hash"), ("check", "old-encoded-hash")]
    assert events[2:] == ([("hash", "SyntheticPassword123!")] if needs_rehash else [])
    assert user.password_hash == ("new-encoded-hash" if needs_rehash else "old-encoded-hash")
    assert user.session_version == 8
    assert fake_db.commit_count == 1


@pytest.mark.parametrize(("verified", "active", "approved"), [(False, True, True), (True, False, True), (True, True, False)])
def test_rejected_login_does_not_inspect_or_rehash_password(monkeypatch, verified, active, approved) -> None:
    user = SimpleNamespace(id=uuid.uuid4(), email="user@example.com", password_hash="old", is_active=active, is_approved=approved)
    fake_db = _FakeDb(execute_row=user)
    monkeypatch.setattr(auth_router, "check_login_throttle", lambda *_a, **_kw: SimpleNamespace(blocked=False, retry_after_seconds=None))
    monkeypatch.setattr(auth_router.rate_limiter, "check", lambda *_a, **_kw: None)
    monkeypatch.setattr(auth_router, "verify_password", lambda *_a: verified)
    monkeypatch.setattr(auth_router, "record_login_failure", lambda *_a: None)
    monkeypatch.setattr(auth_router, "write_audit_event", lambda *_a, **_kw: None)
    monkeypatch.setattr(auth_router, "password_needs_rehash", lambda *_a: pytest.fail("rejected login inspected rehash policy"))
    monkeypatch.setattr(auth_router, "hash_password", lambda *_a: pytest.fail("rejected login rehashed password"))
    with pytest.raises(auth_router.HTTPException) as exc:
        auth_router.login(LoginIn(email=user.email, password="SyntheticPassword123!"), _request(), Response(), fake_db)
    assert exc.value.status_code == 401
    assert user.password_hash == "old"


def test_login_returns_generic_error_for_disabled_user(monkeypatch) -> None:
    user = SimpleNamespace(
        id=uuid.uuid4(),
        email="user@example.com",
        password_hash="stored-hash",
        session_version=1,
        is_active=False,
        is_sysadmin=False,
        is_approved=True,
        approved_at=None,
        approved_by_user_id=None,
        ui_theme=UITheme.SYSTEM,
    )
    fake_db = _FakeDb(execute_row=user)
    recorded_failures: list[tuple[str, str]] = []

    monkeypatch.setattr(auth_router, "check_login_throttle", lambda *_args, **_kwargs: SimpleNamespace(blocked=False, retry_after_seconds=None))
    monkeypatch.setattr(auth_router.rate_limiter, "check", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(auth_router, "verify_password", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(auth_router, "record_login_failure", lambda email, client_ip: recorded_failures.append((email, client_ip)))
    monkeypatch.setattr(auth_router, "write_audit_event", lambda *_args, **_kwargs: None)

    with pytest.raises(auth_router.HTTPException) as exc:
        auth_router.login(LoginIn(email="User@Example.com", password="secret"), _request(), Response(), fake_db)

    assert exc.value.status_code == 401
    assert exc.value.detail == "invalid credentials"
    assert recorded_failures == [("user@example.com", "127.0.0.1")]
    assert fake_db.commit_count == 1
