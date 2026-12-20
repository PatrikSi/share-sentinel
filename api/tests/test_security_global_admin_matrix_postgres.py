"""Global IAM endpoints preserve the session-only sysadmin boundary."""

import uuid
from datetime import timedelta

import pytest
from app.enums import ProjectRole
from app.models import ApiToken
from app.security import hash_external_token
from app.token_scopes import default_scopes_for_project_role
from sqlalchemy import select

pytest_plugins = ["security_contract_support"]
ACTORS = ["anonymous", "disabled", "disabled-token", "unapproved", "unapproved-token", "revoked-session",
    "expired-session", "stale-session", "revoked-token", "expired-token", "outsider", "viewer", "operator", "admin",
    "reader-token", "operator-token", "admin-token", "wrong-scope-token", "sysadmin"]


def _expected(actor):
    if actor in {"anonymous", "disabled", "disabled-token", "revoked-session", "expired-session", "stale-session", "revoked-token", "expired-token"}:
        return 401
    return 200 if actor == "sysadmin" else 403


@pytest.mark.parametrize("actor", ACTORS)
@pytest.mark.parametrize("operation", ["projects", "tokens", "audit", "members"])
def test_global_metadata_is_admitted_only_to_current_sysadmin_sessions(security_data, actor, operation):
    data = security_data
    headers = data.credential(actor)
    before = data.domain_state()
    path = {"projects": "/settings/projects/catalog", "tokens": "/settings/api-tokens", "audit": "/settings/audit",
        "members": "/settings/rbac/project-memberships"}[operation]
    with data.client() as api:
        response = api.get(path, headers=headers)
    assert response.status_code == _expected(actor)
    assert data.domain_state() == before
    if actor != "sysadmin":
        assert "FOREIGN_PRIVATE" not in response.text and "items" not in response.json()
        assert response.headers["cache-control"] == "private, no-store"


@pytest.mark.parametrize("actor", ACTORS)
@pytest.mark.parametrize("operation", ["rename-project", "upsert-member", "revoke-token"])
def test_global_mutations_reject_other_actors_without_target_changes(security_data, actor, operation):
    data = security_data
    headers = data.credential(actor)
    with data.factory.begin() as db:
        token = ApiToken(user_id=data.target, project_id=data.a.project, name="Synthetic global matrix target",
            role=ProjectRole.VIEWER, scopes=default_scopes_for_project_role(ProjectRole.VIEWER),
            token_hash=hash_external_token("synthetic-global-matrix-" + uuid.uuid4().hex),
            expires_at=data.now + timedelta(hours=1))
        db.add(token)
        db.flush()
        token_id = token.id
    before = data.domain_state()
    with data.client() as api:
        if operation == "rename-project":
            response = api.patch(f"/settings/projects/{data.a.project}", headers=headers, json={"name": data.prefix + "-renamed"})
        elif operation == "upsert-member":
            response = api.post("/settings/rbac/project-memberships", headers=headers,
                json={"project_id": str(data.a.project), "user_id": str(data.target), "role": "operator"})
        else:
            response = api.delete(f"/settings/api-tokens/{token_id}", headers=headers)
    assert response.status_code == _expected(actor)
    after = data.domain_state()
    with data.factory() as db:
        token_revoked = db.scalar(select(ApiToken.revoked_at).where(ApiToken.id == token_id)) is not None
    assert token_revoked == (actor == "sysadmin" and operation == "revoke-token")
    if actor != "sysadmin":
        assert before == after
        assert response.headers["cache-control"] == "private, no-store"
    elif operation != "revoke-token":
        assert before != after
