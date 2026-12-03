import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from app import deps as deps_module
from app.deps import (
    AuthContext,
    get_auth_context,
    require_observability_access,
    require_session_user,
    require_sysadmin,
    revalidate_auth_context,
)
from app.enums import ProjectRole
from app.models import ApiToken, ProjectMember, RefreshToken, User
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from starlette.requests import Request


class _ExecuteResult:
    def __init__(self, row: Any | None):
        self._row = row

    def scalar_one_or_none(self):
        return self._row


@dataclass
class _FakeDb:
    token_row: Any | None
    get_map: dict[tuple[Any, Any], Any] = field(default_factory=dict)
    added: list[Any] = field(default_factory=list)

    def execute(self, _stmt):
        return _ExecuteResult(self.token_row)

    def get(self, model, key):
        if isinstance(key, dict):
            key = tuple(sorted(key.items()))
        return self.get_map.get((model, key))

    def add(self, obj):
        self.added.append(obj)


def _request() -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/auth/me",
        "headers": [],
        "query_string": b"",
        "client": ("127.0.0.1", 5000),
        "scheme": "http",
        "server": ("testserver", 80),
    }
    return Request(scope)


def _upload_token_authorization():
    user_id, project_id, token_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    token = SimpleNamespace(
        id=token_id, user_id=user_id, project_id=project_id, role=ProjectRole.OPERATOR,
        scopes=["write:runs"], revoked_at=None, expires_at=datetime.now(tz=UTC) + timedelta(hours=1),
    )
    user = SimpleNamespace(id=user_id, is_active=True, is_approved=True)
    membership = SimpleNamespace(role=ProjectRole.OPERATOR)
    db = _FakeDb(token_row=None)
    db.get_map[(User, user_id)] = user
    db.get_map[(ApiToken, token_id)] = token
    membership_key = (ProjectMember, tuple(sorted({"project_id": project_id, "user_id": user_id}.items())))
    db.get_map[membership_key] = membership
    auth = AuthContext(user_id, token_id, project_id, ProjectRole.OPERATOR, ["write:runs"])
    return auth, db, token, user, membership, membership_key


@pytest.mark.parametrize("change", ["revoked", "expired", "disabled", "unapproved", "removed", "downgraded", "deleted"])
def test_upload_auth_revalidation_rejects_credential_changes(change) -> None:
    auth, db, token, user, membership, membership_key = _upload_token_authorization()
    if change == "revoked":
        token.revoked_at = datetime.now(tz=UTC)
    elif change == "expired":
        token.expires_at = datetime.now(tz=UTC) - timedelta(seconds=1)
    elif change == "disabled":
        user.is_active = False
    elif change == "unapproved":
        user.is_approved = False
    elif change == "removed":
        db.get_map.pop(membership_key)
    elif change == "downgraded":
        membership.role = ProjectRole.VIEWER
    else:
        db.get_map.pop((ApiToken, token.id))

    with pytest.raises(HTTPException) as exc:
        revalidate_auth_context(auth, db)
    assert exc.value.status_code == 401


def test_upload_auth_revalidation_refreshes_token_scopes_and_role() -> None:
    auth, db, token, *_ = _upload_token_authorization()
    token.scopes = ["read:runs"]
    token.role = ProjectRole.VIEWER
    current = revalidate_auth_context(auth, db)
    assert current.token_role == ProjectRole.VIEWER
    assert current.token_scopes == ["read:runs"]
    with pytest.raises(HTTPException) as exc:
        deps_module.require_token_scopes("write:runs")(current)
    assert exc.value.status_code == 403


@pytest.mark.parametrize("change", ["version", "session_revoked", "session_expired", "session_deleted"])
def test_upload_auth_revalidation_checks_session_revocation(change) -> None:
    user_id, session_id = uuid.uuid4(), uuid.uuid4()
    auth = AuthContext(user_id, None, None, None, None, session_version=1, session_id=session_id)
    db = _FakeDb(token_row=None)
    user = SimpleNamespace(id=user_id, is_active=True, is_approved=True, session_version=1)
    refresh = SimpleNamespace(user_id=user_id, revoked_at=None, expires_at=datetime.now(tz=UTC) + timedelta(hours=1))
    db.get_map[(User, user_id)] = user
    db.get_map[(RefreshToken, session_id)] = refresh
    if change == "version":
        user.session_version = 2
    elif change == "session_revoked":
        refresh.revoked_at = datetime.now(tz=UTC)
    elif change == "session_expired":
        refresh.expires_at = datetime.now(tz=UTC) - timedelta(seconds=1)
    else:
        db.get_map.pop((RefreshToken, session_id))
    with pytest.raises(HTTPException) as exc:
        revalidate_auth_context(auth, db)
    assert exc.value.status_code == 401


def test_upload_auth_revalidation_accepts_current_session() -> None:
    user_id = uuid.uuid4()
    auth = AuthContext(user_id, None, None, None, None, session_version=2)
    db = _FakeDb(token_row=None)
    db.get_map[(User, user_id)] = SimpleNamespace(is_active=True, is_approved=True, session_version=2)
    assert revalidate_auth_context(auth, db) is auth


def test_api_token_auth_rejects_missing_project_membership() -> None:
    user_id = uuid.uuid4()
    project_id = uuid.uuid4()
    token = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=user_id,
        project_id=project_id,
        role=ProjectRole.ADMIN,
        scopes=["read:projects"],
        expires_at=datetime.now(tz=UTC) + timedelta(hours=1),
        last_used_at=None,
    )
    user = SimpleNamespace(id=user_id, is_active=True, is_approved=True)
    fake_db = _FakeDb(token_row=token)
    fake_db.get_map[(User, user_id)] = user

    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="test-token")
    with pytest.raises(HTTPException) as exc:
        get_auth_context(_request(), credentials, fake_db)

    assert exc.value.status_code == 401


def test_api_token_auth_rejects_token_role_above_membership() -> None:
    user_id = uuid.uuid4()
    project_id = uuid.uuid4()
    token = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=user_id,
        project_id=project_id,
        role=ProjectRole.ADMIN,
        scopes=["read:projects"],
        expires_at=datetime.now(tz=UTC) + timedelta(hours=1),
        last_used_at=None,
    )
    user = SimpleNamespace(id=user_id, is_active=True, is_approved=True)
    membership = SimpleNamespace(project_id=project_id, user_id=user_id, role=ProjectRole.VIEWER)

    fake_db = _FakeDb(token_row=token)
    fake_db.get_map[(User, user_id)] = user
    fake_db.get_map[(ProjectMember, tuple(sorted({"project_id": project_id, "user_id": user_id}.items())))] = membership

    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="test-token")
    with pytest.raises(HTTPException) as exc:
        get_auth_context(_request(), credentials, fake_db)

    assert exc.value.status_code == 401


def test_api_token_auth_accepts_membership_and_updates_last_used(monkeypatch) -> None:
    user_id = uuid.uuid4()
    project_id = uuid.uuid4()
    token = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=user_id,
        project_id=project_id,
        role=ProjectRole.OPERATOR,
        scopes=["read:runs"],
        expires_at=datetime.now(tz=UTC) + timedelta(hours=1),
        last_used_at=None,
    )
    user = SimpleNamespace(id=user_id, is_active=True, is_approved=True)
    membership = SimpleNamespace(project_id=project_id, user_id=user_id, role=ProjectRole.ADMIN)

    fake_db = _FakeDb(token_row=token)
    fake_db.get_map[(User, user_id)] = user
    fake_db.get_map[(ProjectMember, tuple(sorted({"project_id": project_id, "user_id": user_id}.items())))] = membership
    persisted: list[tuple[uuid.UUID, datetime]] = []
    monkeypatch.setattr("app.deps._persist_api_token_last_used", lambda token_id, last_used_at: persisted.append((token_id, last_used_at)))

    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="test-token")
    auth = get_auth_context(_request(), credentials, fake_db)

    assert auth.user_id == user_id
    assert auth.token_id == token.id
    assert auth.token_project_id == project_id
    assert auth.token_role == ProjectRole.OPERATOR
    assert auth.token_scopes == ["read:runs"]
    assert token.last_used_at is not None
    assert persisted == [(token.id, token.last_used_at)]
    assert fake_db.added == []


def test_access_token_auth_rejects_revoked_session_version(monkeypatch) -> None:
    user_id = uuid.uuid4()
    user = SimpleNamespace(id=user_id, is_active=True, is_approved=True, session_version=3)
    fake_db = _FakeDb(token_row=None)
    fake_db.get_map[(User, user_id)] = user

    monkeypatch.setattr(deps_module, "decode_access_token", lambda _token: {"sub": str(user_id), "sv": 2})

    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="a.b.c")
    with pytest.raises(HTTPException) as exc:
        get_auth_context(_request(), credentials, fake_db)

    assert exc.value.status_code == 401
    assert exc.value.detail == "session revoked"


def test_access_token_auth_rejects_revoked_refresh_session(monkeypatch) -> None:
    user_id = uuid.uuid4()
    refresh_token_id = uuid.uuid4()
    user = SimpleNamespace(id=user_id, is_active=True, is_approved=True, session_version=1)
    refresh_token = SimpleNamespace(
        id=refresh_token_id,
        user_id=user_id,
        revoked_at=datetime.now(tz=UTC),
        expires_at=datetime.now(tz=UTC) + timedelta(hours=1),
    )
    fake_db = _FakeDb(token_row=None)
    fake_db.get_map[(User, user_id)] = user
    fake_db.get_map[(RefreshToken, refresh_token_id)] = refresh_token

    monkeypatch.setattr(
        deps_module,
        "decode_access_token",
        lambda _token: {"sub": str(user_id), "sv": 1, "sid": str(refresh_token_id)},
    )

    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="a.b.c")
    with pytest.raises(HTTPException) as exc:
        get_auth_context(_request(), credentials, fake_db)

    assert exc.value.status_code == 401
    assert exc.value.detail == "session revoked"


def test_access_token_auth_preserves_session_identity_for_later_revalidation(monkeypatch) -> None:
    user_id, session_id = uuid.uuid4(), uuid.uuid4()
    db = _FakeDb(token_row=None)
    db.get_map[(User, user_id)] = SimpleNamespace(is_active=True, is_approved=True, session_version=3)
    db.get_map[(RefreshToken, session_id)] = SimpleNamespace(
        user_id=user_id, revoked_at=None, expires_at=datetime.now(tz=UTC) + timedelta(hours=1),
    )
    monkeypatch.setattr(deps_module, "decode_access_token", lambda _: {"sub": str(user_id), "sv": 3, "sid": str(session_id)})
    auth = get_auth_context(_request(), HTTPAuthorizationCredentials(scheme="Bearer", credentials="a.b.c"), db)
    assert auth.session_version == 3
    assert auth.session_id == session_id
    assert revalidate_auth_context(auth, db) is auth


def test_require_session_user_rejects_api_token_auth() -> None:
    auth = SimpleNamespace(token_id=uuid.uuid4())
    user = SimpleNamespace(id=uuid.uuid4(), is_sysadmin=False)

    with pytest.raises(HTTPException) as exc:
        require_session_user(auth, user)

    assert exc.value.status_code == 403
    assert exc.value.detail == "user login required"


def test_require_sysadmin_rejects_api_token_auth() -> None:
    auth = SimpleNamespace(token_id=uuid.uuid4())
    user = SimpleNamespace(id=uuid.uuid4(), is_sysadmin=True)

    with pytest.raises(HTTPException) as exc:
        require_sysadmin(auth, user)

    assert exc.value.status_code == 403
    assert exc.value.detail == "user login required"


def test_observability_access_accepts_dedicated_token(monkeypatch) -> None:
    token = "metrics-" + "x" * 40
    monkeypatch.setattr(deps_module, "get_settings", lambda: SimpleNamespace(metrics_bearer_token=token))
    request = _request()

    result = require_observability_access(
        request,
        HTTPAuthorizationCredentials(scheme="Bearer", credentials=token),
        _FakeDb(token_row=None),
    )

    assert result is None
    assert request.state.token_scopes is None


def test_observability_access_rejects_wrong_dedicated_token(monkeypatch) -> None:
    monkeypatch.setattr(
        deps_module,
        "get_settings",
        lambda: SimpleNamespace(metrics_bearer_token="metrics-" + "x" * 40),
    )

    with pytest.raises(HTTPException) as exc:
        require_observability_access(
            _request(),
            HTTPAuthorizationCredentials(scheme="Bearer", credentials="metrics-" + "y" * 40),
            _FakeDb(token_row=None),
        )

    assert exc.value.status_code == 401
