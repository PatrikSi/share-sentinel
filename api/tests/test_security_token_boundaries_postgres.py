"""Project-scoped credentials cannot manage another project's credentials."""

import queue
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from app.enums import ProjectRole
from app.models import ApiToken, AuditEvent, Project, ProjectMember, User
from app.security import hash_external_token
from app.token_scopes import default_scopes_for_project_role
from sqlalchemy import event, select, text, update

pytest_plugins = ["security_contract_support"]


def _foreign_token(data):
    with data.factory.begin() as db:
        db.get(ProjectMember, {"project_id": data.b.project, "user_id": data.actor}).role = ProjectRole.ADMIN
        token = ApiToken(user_id=data.actor, project_id=data.b.project, role=ProjectRole.VIEWER,
            name="FOREIGN_PRIVATE credential", token_hash=hash_external_token("synthetic-foreign-" + uuid.uuid4().hex),
            scopes=default_scopes_for_project_role(ProjectRole.VIEWER), expires_at=data.now + timedelta(hours=1))
        db.add(token)
        db.flush()
        return token.id


def test_project_token_cannot_list_its_owners_other_project_credentials(security_data):
    data = security_data
    target = _foreign_token(data)
    headers = data.credential("admin-token")
    with data.client() as api:
        response = api.get("/auth/api-tokens", headers=headers)
    assert response.status_code == 200
    assert "FOREIGN_PRIVATE" not in response.text
    assert all(row["project_id"] == str(data.a.project) for row in response.json())
    with data.client() as api:
        owner = api.get("/auth/api-tokens", headers=data.credential("admin"))
    assert owner.status_code == 200
    assert str(target) in {row["id"] for row in owner.json()}, "owner session remains able to manage its own credentials"


def test_project_token_cannot_revoke_its_owners_other_project_credential(security_data):
    data = security_data
    target = _foreign_token(data)
    with data.client() as api:
        response = api.delete(f"/auth/api-tokens/{target}", headers=data.credential("admin-token"))
    assert response.status_code == 404
    with data.factory() as db:
        assert db.get(ApiToken, target).revoked_at is None
        assert db.scalars(select(AuditEvent).where(AuditEvent.action == "API_TOKEN_REVOKED")).all() == []


def test_new_token_cannot_be_published_after_session_revocation_during_project_fk_wait(security_data, security_redis):
    data = security_data
    headers = data.credential("admin")
    waiting = queue.Queue()

    def observe(connection, _cursor, statement, _parameters, _execution_context, _executemany):
        if ("api_tokens" in statement and statement.lstrip().startswith("INSERT ")) or ("projects" in statement and "FOR " in statement):
            waiting.put(connection.connection.driver_connection.info.backend_pid)

    def request():
        with data.client() as api:
            return api.post("/auth/api-tokens", headers=headers,
                json={"project_id": str(data.a.project), "role": "viewer", "name": "Must not be minted"})

    with data.factory() as holder:
        holder.execute(select(Project.id).where(Project.id == data.a.project).with_for_update()).scalar_one()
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
                    pytest.fail("token request did not reach its project publication wait")
                holder.execute(update(User).where(User.id == data.actor).values(session_version=2))
                holder.commit()
                response = future.result(timeout=5)
        finally:
            holder.rollback()
            event.remove(data.engine, "before_cursor_execute", observe)
    assert response.status_code == 401, (response.status_code, "token" in response.json())
    assert "token" not in response.json()
    with data.factory() as db:
        assert db.scalars(select(ApiToken).where(ApiToken.name == "Must not be minted")).all() == []
        assert db.scalars(select(AuditEvent).where(AuditEvent.action == "API_TOKEN_CREATED")).all() == []


def test_current_admin_can_mint_use_list_and_revoke_a_project_scoped_token(security_data, security_redis):
    data = security_data
    owner = data.credential("admin")
    with data.client() as api:
        created = api.post("/auth/api-tokens", headers=owner,
            json={"project_id": str(data.a.project), "role": "viewer", "name": "Synthetic admitted credential"})
        assert created.status_code == 200
        payload = created.json()
        raw = payload["token"]
        token_id = uuid.UUID(payload["token_meta"]["id"])
        bearer = {"Authorization": "Bearer " + raw}
        assert api.get(f"/projects/{data.a.project}/sources", headers=bearer).status_code == 200
        assert api.get(f"/projects/{data.b.project}/sources", headers=bearer).status_code == 403
        listed = api.get("/auth/api-tokens", headers=owner)
        assert listed.status_code == 200 and raw not in listed.text
        assert api.delete(f"/auth/api-tokens/{token_id}", headers=owner).status_code == 200
        assert api.get(f"/projects/{data.a.project}/sources", headers=bearer).status_code == 401
    with data.factory() as db:
        token = db.get(ApiToken, token_id)
        assert token.token_hash == hash_external_token(raw) and token.token_hash != raw
        assert token.revoked_at is not None
