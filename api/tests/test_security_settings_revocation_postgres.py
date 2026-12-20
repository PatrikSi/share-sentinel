"""Global administration must reauthorize after real target-row waits too."""

import queue
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from app.enums import ProjectRole
from app.models import ApiToken, AuditEvent, Project, ProjectMember, RefreshToken, User
from app.security import hash_external_token
from app.token_scopes import default_scopes_for_project_role
from sqlalchemy import event, select, text, update

pytest_plugins = ["security_contract_support"]
OPERATIONS = ["rename", "delete-project", "create-token", "update-token", "rotate-token", "revoke-token",
    "upsert-member", "remove-member", "assign-projects"]


@pytest.mark.parametrize("kind", OPERATIONS)
@pytest.mark.parametrize("change", ["session-version", "refresh-revoked", "sysadmin"])
def test_settings_write_does_not_publish_after_completed_revocation(security_data, kind, change):
    data = security_data
    headers = data.credential("sysadmin")
    with data.factory.begin() as db:
        token = ApiToken(user_id=data.target, project_id=data.a.project, name="Synthetic global target",
            role=ProjectRole.VIEWER, scopes=default_scopes_for_project_role(ProjectRole.VIEWER),
            token_hash=hash_external_token("synthetic-global-target-" + uuid.uuid4().hex),
            expires_at=data.now + timedelta(hours=1))
        db.add(token)
        db.flush()
        token_id, original_hash = token.id, token.token_hash
    before = data.domain_state()
    model = Project if kind in {"rename", "delete-project", "create-token"} else (
        ProjectMember if kind in {"upsert-member", "remove-member", "assign-projects"} else ApiToken)
    waiting = queue.Queue()

    def observe(connection, _cursor, statement, _parameters, _context, _many):
        if (model.__tablename__ in statement or (kind == "create-token" and "api_tokens" in statement)) and ("FOR UPDATE" in statement or "FOR NO KEY UPDATE" in statement or
                statement.lstrip().startswith(("UPDATE ", "INSERT ", "DELETE "))):
            waiting.put(connection.connection.driver_connection.info.backend_pid)

    def request():
        with data.client() as api:
            if kind == "rename":
                return api.patch(f"/settings/projects/{data.a.project}", headers=headers, json={"name": data.prefix + "-renamed"})
            if kind == "delete-project":
                return api.request("DELETE", f"/settings/projects/{data.a.project}", headers=headers,
                    json={"confirm_name": data.prefix + "-A"})
            if kind == "create-token":
                return api.post("/settings/api-tokens", headers=headers, json={"user_id": str(data.target),
                    "project_id": str(data.a.project), "role": "viewer", "name": "Synthetic new global target"})
            if kind == "update-token":
                return api.patch(f"/settings/api-tokens/{token_id}", headers=headers, json={"name": "Unauthorized rename"})
            if kind == "rotate-token":
                return api.post(f"/settings/api-tokens/{token_id}/rotate", headers=headers)
            if kind == "revoke-token":
                return api.delete(f"/settings/api-tokens/{token_id}", headers=headers)
            if kind == "upsert-member":
                return api.post("/settings/rbac/project-memberships", headers=headers,
                    json={"project_id": str(data.a.project), "user_id": str(data.target), "role": "operator"})
            if kind == "remove-member":
                return api.delete(f"/settings/rbac/project-memberships/{data.a.project}/{data.target}", headers=headers)
            return api.post(f"/settings/rbac/users/{data.target}/assign-all-projects", headers=headers,
                json={"role": "operator", "overwrite_existing": True})

    with data.factory() as holder:
        if model is ProjectMember:
            stmt = select(ProjectMember.user_id).where(ProjectMember.project_id == data.a.project, ProjectMember.user_id == data.target)
        else:
            stmt = select(model.id).where(model.id == (data.a.project if model is Project else token_id))
        holder.execute(stmt.with_for_update()).scalar_one()
        event.listen(data.engine, "before_cursor_execute", observe)
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(request)
                pid = waiting.get(timeout=2)
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    with data.engine.connect() as observer:
                        if observer.execute(text("SELECT wait_event_type FROM pg_stat_activity WHERE pid=:pid"), {"pid": pid}).scalar() == "Lock":
                            break
                    time.sleep(0.005)
                else:
                    pytest.fail("global administration did not reach its target-row wait")
                if change == "session-version":
                    holder.execute(update(User).where(User.id == data.actor).values(session_version=2))
                elif change == "sysadmin":
                    holder.execute(update(User).where(User.id == data.actor).values(is_sysadmin=False))
                else:
                    holder.execute(update(RefreshToken).where(RefreshToken.id == data.refresh).values(revoked_at=data.now))
                holder.commit()
                response = future.result(timeout=5)
        finally:
            holder.rollback()
            event.remove(data.engine, "before_cursor_execute", observe)
    assert response.status_code == (403 if change == "sysadmin" else 401), response.status_code
    after = data.domain_state()
    for key in ["projects", "members", "sources", "findings"]:
        assert after[key] == before[key]
    with data.factory() as db:
        token = db.get(ApiToken, token_id)
        assert token is not None and token.token_hash == original_hash and token.revoked_at is None
        assert token.name == "Synthetic global target"
        assert len(db.scalars(select(ApiToken).where(ApiToken.user_id == data.target)).all()) == 1
        assert not db.scalars(select(AuditEvent).where(AuditEvent.action.like("SETTINGS_%"),
            AuditEvent.actor_user_id == data.actor)).all()


def test_current_global_administrator_has_positive_mutation_and_rotation_controls(security_data):
    data = security_data
    headers = data.credential("sysadmin")
    with data.client() as api:
        renamed = api.patch(f"/settings/projects/{data.b.project}", headers=headers, json={"name": data.prefix + "-renamed"})
        assert renamed.status_code == 200 and renamed.json()["name"] == data.prefix + "-renamed"
        created = api.post("/settings/api-tokens", headers=headers, json={"user_id": str(data.target),
            "project_id": str(data.a.project), "role": "viewer", "name": "Synthetic admitted token"})
        assert created.status_code == 200
        token_id = created.json()["token_meta"]["id"]
        old = {"Authorization": "Bearer " + created.json()["token"]}
        assert api.get(f"/projects/{data.a.project}", headers=old).status_code == 200
        changed = api.patch(f"/settings/api-tokens/{token_id}", headers=headers, json={"name": "Synthetic renamed token"})
        assert changed.status_code == 200 and changed.json()["name"] == "Synthetic renamed token"
        assert "token_hash" not in changed.json() and "token" not in changed.json()
        rotated = api.post(f"/settings/api-tokens/{token_id}/rotate", headers=headers)
        assert rotated.status_code == 200
        current = {"Authorization": "Bearer " + rotated.json()["token"]}
        assert api.get(f"/projects/{data.a.project}", headers=old).status_code == 401
        assert api.get(f"/projects/{data.a.project}", headers=current).status_code == 200
        assert api.delete(f"/settings/api-tokens/{token_id}", headers=headers).status_code == 200
        assert api.get(f"/projects/{data.a.project}", headers=current).status_code == 401
        assert api.post("/settings/rbac/project-memberships", headers=headers,
            json={"project_id": str(data.a.project), "user_id": str(data.target), "role": "operator"}).status_code == 200
        assigned = api.post(f"/settings/rbac/users/{data.target}/assign-all-projects", headers=headers,
            json={"role": "viewer", "overwrite_existing": True})
        assert assigned.status_code == 200 and assigned.json()["assigned_projects"] == 2
        assert api.delete(f"/settings/rbac/project-memberships/{data.a.project}/{data.target}", headers=headers).status_code == 200
        deleted = api.request("DELETE", f"/settings/projects/{data.b.project}", headers=headers,
            json={"confirm_name": data.prefix + "-renamed"})
        assert deleted.status_code == 200
    with data.factory() as db:
        assert db.get(Project, data.b.project) is None
        assert db.get(ProjectMember, {"project_id": data.a.project, "user_id": data.target}) is None
