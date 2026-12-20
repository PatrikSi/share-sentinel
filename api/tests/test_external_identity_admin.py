import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from app.deps import AuthContext
from app.models import ExternalIdentity, User
from app.routers import users
from app.schemas import ExternalIdentityAdminCreateIn, ExternalIdentityAdminUnlinkIn
from fastapi import HTTPException
from starlette.requests import Request


@pytest.fixture(autouse=True)
def _stub_native_admission(monkeypatch):
    # Native IAM capability cases cover real target waits and actor locks.
    monkeypatch.setattr(users, "_lock_admin_target", lambda db, auth, user_id: (db.get(User, user_id), auth))
    monkeypatch.setattr(users, "lock_sysadmin_guard", lambda _db: None)
    monkeypatch.setattr(users, "lock_sysadmin_mutation_actor", lambda auth, _db: auth)


class _Result:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value

    def scalars(self):
        return self

    def all(self):
        return list(self.value)


class _Db:
    def __init__(self, *, execute_values=None, get_map=None):
        self.execute_values = list(execute_values or [])
        self.get_map = dict(get_map or {})
        self.added = []
        self.deleted = []
        self.commits = 0
        self.rollbacks = 0

    def execute(self, _statement):
        if not self.execute_values:
            raise AssertionError("unexpected execute")
        return _Result(self.execute_values.pop(0))

    def get(self, model, key):
        return self.get_map.get((model, key))

    def add(self, value):
        self.added.append(value)

    def delete(self, value):
        self.deleted.append(value)

    def flush(self):
        for value in self.added:
            if getattr(value, "id", None) is None:
                value.id = uuid.uuid4()
            if getattr(value, "created_at", None) is None:
                value.created_at = datetime.now(tz=UTC)

    def refresh(self, _value):
        return None

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def _request(method: str) -> Request:
    return Request(
        {
            "type": "http",
            "method": method,
            "path": "/users/external-identities",
            "headers": [],
            "query_string": b"",
            "client": ("127.0.0.1", 5000),
            "scheme": "https",
            "server": ("sentinel.example.com", 443),
        }
    )


def _auth(user_id: uuid.UUID) -> AuthContext:
    return AuthContext(user_id=user_id, token_id=None, token_project_id=None, token_role=None, token_scopes=None)


def _settings():
    return SimpleNamespace(oidc_enabled=True, oidc_issuer="https://id.example.com/tenant")


def _user(user_id: uuid.UUID):
    return SimpleNamespace(id=user_id, email="analyst@example.com", session_version=1)


def _identity(user_id: uuid.UUID, identity_id: uuid.UUID | None = None) -> ExternalIdentity:
    return ExternalIdentity(
        id=identity_id or uuid.uuid4(),
        user_id=user_id,
        identity_key="a" * 64,
        issuer_key="b" * 64,
        issuer="https://id.example.com/tenant",
        subject="provider-subject",
        email_at_link="analyst@example.com",
        created_at=datetime.now(tz=UTC),
        last_login_at=None,
    )


def test_sysadmin_can_prebind_exact_provider_subject_with_confirmation(monkeypatch) -> None:
    target_id = uuid.uuid4()
    actor_id = uuid.uuid4()
    target = _user(target_id)
    db = _Db(execute_values=[None, None], get_map={(User, target_id): target})
    audits: list[dict] = []
    monkeypatch.setattr(users, "get_settings", _settings)
    monkeypatch.setattr(users, "write_audit_event", lambda *_args, **kwargs: audits.append(kwargs))

    result = users.bind_external_identity(
        target_id,
        ExternalIdentityAdminCreateIn(
            subject="provider-subject",
            confirm_email=target.email,
            expected_issuer=_settings().oidc_issuer,
        ),
        _request("POST"),
        db,
        _auth(actor_id),
        _auth(actor_id),
        SimpleNamespace(id=actor_id),
    )

    assert result.user_id == target_id
    assert result.subject == "provider-subject"
    assert result.last_login_at is None
    assert audits[-1]["action"] == "EXTERNAL_IDENTITY_LINKED_BY_ADMIN"
    assert "provider-subject" not in str(audits[-1]["metadata"])
    assert db.commits == 1


def test_prebind_rejects_wrong_confirmation_and_cross_user_subject(monkeypatch) -> None:
    target_id = uuid.uuid4()
    actor_id = uuid.uuid4()
    target = _user(target_id)
    monkeypatch.setattr(users, "get_settings", _settings)
    payload = ExternalIdentityAdminCreateIn(
        subject="provider-subject",
        confirm_email="other@example.com",
        expected_issuer=_settings().oidc_issuer,
    )

    with pytest.raises(HTTPException) as wrong_confirmation:
        users.bind_external_identity(
            target_id,
            payload,
            _request("POST"),
            _Db(get_map={(User, target_id): target}),
            _auth(actor_id),
            _auth(actor_id),
            SimpleNamespace(id=actor_id),
        )
    assert wrong_confirmation.value.status_code == 400

    existing = _identity(uuid.uuid4())
    with pytest.raises(HTTPException) as conflict:
        users.bind_external_identity(
            target_id,
            ExternalIdentityAdminCreateIn(
                subject="provider-subject",
                confirm_email=target.email,
                expected_issuer=_settings().oidc_issuer,
            ),
            _request("POST"),
            _Db(execute_values=[existing], get_map={(User, target_id): target}),
            _auth(actor_id),
            _auth(actor_id),
            SimpleNamespace(id=actor_id),
        )
    assert conflict.value.status_code == 409


def test_prebind_rejects_a_provider_change_after_the_page_loaded(monkeypatch) -> None:
    target_id = uuid.uuid4()
    actor_id = uuid.uuid4()
    monkeypatch.setattr(users, "get_settings", _settings)

    with pytest.raises(HTTPException) as changed:
        users.bind_external_identity(
            target_id,
            ExternalIdentityAdminCreateIn(
                subject="provider-subject",
                confirm_email="analyst@example.com",
                expected_issuer="https://previous-id.example.com/tenant",
            ),
            _request("POST"),
            _Db(),
            _auth(actor_id),
            _auth(actor_id),
            SimpleNamespace(id=actor_id),
        )

    assert changed.value.status_code == 409
    assert "refresh" in changed.value.detail


@pytest.mark.parametrize("subject", ["provider\x00subject", "provider\nsubject"])
def test_prebind_schema_rejects_provider_subject_control_characters(subject: str) -> None:
    with pytest.raises(ValueError, match="control characters"):
        ExternalIdentityAdminCreateIn(
            subject=subject,
            confirm_email="analyst@example.com",
            expected_issuer=_settings().oidc_issuer,
        )


def test_unlink_requires_another_sysadmin_and_revokes_user_sessions(monkeypatch) -> None:
    target_id = uuid.uuid4()
    identity = _identity(target_id)
    target = _user(target_id)
    payload = ExternalIdentityAdminUnlinkIn(confirm_email=target.email)

    with pytest.raises(HTTPException) as self_unlink:
        users.unlink_external_identity(
            target_id,
            identity.id,
            payload,
            _request("DELETE"),
            _Db(),
            _auth(target_id),
            _auth(target_id),
            SimpleNamespace(id=target_id),
        )
    assert self_unlink.value.status_code == 400

    actor_id = uuid.uuid4()
    db = _Db(execute_values=[identity, target])
    audits: list[dict] = []
    monkeypatch.setattr(users, "_revoke_active_refresh_tokens", lambda *_args: 3)
    monkeypatch.setattr(users, "write_audit_event", lambda *_args, **kwargs: audits.append(kwargs))

    result = users.unlink_external_identity(
        target_id,
        identity.id,
        payload,
        _request("DELETE"),
        db,
        _auth(actor_id),
        _auth(actor_id),
        SimpleNamespace(id=actor_id),
    )

    assert result == {"ok": True}
    assert db.deleted == [identity]
    assert target.session_version == 2
    assert audits[-1]["metadata"]["revoked_sessions"] == 3
    assert db.commits == 1


def test_sysadmin_lists_only_the_selected_users_bindings(monkeypatch) -> None:
    target_id = uuid.uuid4()
    target = _user(target_id)
    identity = _identity(target_id)
    db = _Db(execute_values=[[identity]], get_map={(User, target_id): target})
    actor_id = uuid.uuid4()
    audits: list[dict] = []

    monkeypatch.setattr(users, "write_audit_event", lambda *_args, **kwargs: audits.append(kwargs))
    result = users.list_external_identities(
        target_id,
        _request("GET"),
        db,
        _auth(actor_id),
        _auth(actor_id),
        SimpleNamespace(id=actor_id),
    )

    assert [entry.id for entry in result] == [identity.id]
    assert audits[-1]["action"] == "EXTERNAL_IDENTITIES_VIEWED"
    assert audits[-1]["metadata"]["identity_count"] == 1
    assert "provider-subject" not in str(audits[-1]["metadata"])
    assert db.commits == 1


def test_repeating_the_same_prebind_is_an_audited_noop(monkeypatch) -> None:
    target_id = uuid.uuid4()
    actor_id = uuid.uuid4()
    target = _user(target_id)
    existing = _identity(target_id)
    existing.identity_key = users.identity_key(_settings().oidc_issuer, existing.subject)
    existing.issuer_key = users.issuer_key(_settings().oidc_issuer)
    db = _Db(execute_values=[existing], get_map={(User, target_id): target})
    audits: list[dict] = []
    monkeypatch.setattr(users, "get_settings", _settings)
    monkeypatch.setattr(users, "write_audit_event", lambda *_args, **kwargs: audits.append(kwargs))

    result = users.bind_external_identity(
        target_id,
        ExternalIdentityAdminCreateIn(
            subject=existing.subject,
            confirm_email=target.email,
            expected_issuer=_settings().oidc_issuer,
        ),
        _request("POST"),
        db,
        _auth(actor_id),
        _auth(actor_id),
        SimpleNamespace(id=actor_id),
    )

    assert result.id == existing.id
    assert audits[-1]["action"] == "EXTERNAL_IDENTITY_BIND_NOOP"
    assert audits[-1]["metadata"]["reason"] == "already_bound_to_requested_user"
    assert db.added == []
    assert db.commits == 1
