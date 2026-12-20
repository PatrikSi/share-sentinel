"""Capability-creating IAM operations honor the same publication boundary."""

import queue
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from app.models import ExternalIdentity, ProjectMember, User
from app.routers import users
from app.services.oidc import identity_key, issuer_key
from sqlalchemy import event, select, text, update

pytest_plugins = ["security_contract_support"]
ISSUER = "http://127.0.0.1:1/synthetic-not-contacted-issuer"


@pytest.mark.parametrize("kind", ["user-create", "project-create", "assign-projects", "bind-identity", "unlink-identity"])
def test_iam_capability_is_not_published_after_completed_session_revocation(security_data, monkeypatch, kind):
    data = security_data
    headers = data.credential("sysadmin")
    email = f"{data.prefix}-target@example.com"
    if kind in {"bind-identity", "unlink-identity"}:
        # Manual binding uses configured issuer identity only, no IdP network.
        monkeypatch.setattr(users, "get_settings", lambda: SimpleNamespace(oidc_enabled=True, oidc_issuer=ISSUER))
    binding_id = None
    if kind == "unlink-identity":
        with data.factory.begin() as db:
            binding = ExternalIdentity(user_id=data.target, issuer=ISSUER, subject="synthetic-subject",
                issuer_key=issuer_key(ISSUER), identity_key=identity_key(ISSUER, "synthetic-subject"), email_at_link=email)
            db.add(binding)
            db.flush()
            binding_id = binding.id
    waiting = queue.Queue()

    def observe(connection, _cursor, statement, _parameters, _execution_context, _executemany):
        if ("FOR UPDATE" in statement or "FOR NO KEY UPDATE" in statement or statement.lstrip().startswith(("UPDATE ", "INSERT "))):
            if any(table in statement for table in ["users", "project_members", "external_identities"]):
                waiting.put(connection.connection.driver_connection.info.backend_pid)

    def request():
        with data.client() as api:
            if kind == "user-create":
                return api.post("/users", headers=headers, json={"email": f"{data.prefix}-created@example.com",
                    "password": "OnlySyntheticPassword123!", "is_sysadmin": True})
            if kind == "project-create":
                return api.post("/projects", headers=headers, json={"name": data.prefix + "-created"})
            if kind == "assign-projects":
                return api.post(f"/users/{data.target}/assign-all-projects", headers=headers,
                    json={"role": "operator", "overwrite_existing": True})
            if kind == "bind-identity":
                return api.post(f"/users/{data.target}/external-identities", headers=headers,
                    json={"subject": "synthetic-subject", "confirm_email": email, "expected_issuer": ISSUER})
            return api.request("DELETE", f"/users/{data.target}/external-identities/{binding_id}", headers=headers,
                json={"confirm_email": email})

    with data.factory() as holder:
        if kind in {"user-create", "project-create"}:
            holder.execute(select(User.id).where(User.id == data.actor).with_for_update()).scalar_one()
        elif kind == "assign-projects":
            holder.execute(select(ProjectMember.user_id).where(ProjectMember.project_id == data.a.project,
                ProjectMember.user_id == data.target).with_for_update()).scalar_one()
        else:
            holder.execute(select(User.id).where(User.id == data.target).with_for_update()).scalar_one()
        event.listen(data.engine, "before_cursor_execute", observe)
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(request)
                pid = waiting.get(timeout=3)
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    with data.engine.connect() as observer:
                        if observer.execute(text("SELECT wait_event_type FROM pg_stat_activity WHERE pid=:pid"), {"pid": pid}).scalar() == "Lock":
                            break
                    time.sleep(0.005)
                else:
                    pytest.fail("capability request did not reach its publication lock wait")
                holder.execute(update(User).where(User.id == data.actor).values(session_version=2))
                holder.commit()
                response = future.result(timeout=5)
        finally:
            holder.rollback()
            event.remove(data.engine, "before_cursor_execute", observe)
    assert response.status_code == 401, response.status_code
    with data.factory() as db:
        assert db.get(User, data.target).session_version == 1
        if kind == "bind-identity":
            assert db.scalars(select(ExternalIdentity).where(ExternalIdentity.user_id == data.target)).all() == []
        elif kind == "unlink-identity":
            assert db.get(ExternalIdentity, binding_id) is not None
        elif kind == "user-create":
            assert db.scalars(select(User).where(User.email == f"{data.prefix}-created@example.com")).all() == []
        elif kind == "assign-projects":
            memberships = db.scalars(select(ProjectMember).where(ProjectMember.user_id == data.target)).all()
            assert len(memberships) == 1 and memberships[0].role.value == "viewer"


@pytest.mark.parametrize("kind", ["user-create", "assign-projects", "bind-unlink"])
def test_current_sysadmin_has_positive_capability_controls(security_data, security_redis, monkeypatch, kind):
    data = security_data
    headers = data.credential("sysadmin")
    if kind == "bind-unlink":
        monkeypatch.setattr(users, "get_settings", lambda: SimpleNamespace(oidc_enabled=True, oidc_issuer=ISSUER))
    with data.client() as api:
        if kind == "user-create":
            response = api.post("/users", headers=headers, json={"email": f"{data.prefix}-created@example.com",
                "password": "OnlySyntheticPassword123!", "add_to_all_projects": True})
            assert response.status_code == 200
            assert "password" not in response.json()
            created_id = response.json()["id"]
            with data.factory() as db:
                import uuid
                assert len(db.scalars(select(ProjectMember).where(ProjectMember.user_id == uuid.UUID(created_id))).all()) == 2
        elif kind == "assign-projects":
            response = api.post(f"/users/{data.target}/assign-all-projects", headers=headers,
                json={"role": "operator", "overwrite_existing": True})
            assert response.status_code == 200 and response.json()["assigned_projects"] == 2
            with data.factory() as db:
                assert {row.role.value for row in db.scalars(select(ProjectMember).where(ProjectMember.user_id == data.target))} == {"operator"}
        else:
            created = api.post(f"/users/{data.target}/external-identities", headers=headers,
                json={"subject": "synthetic-subject", "confirm_email": f"{data.prefix}-target@example.com", "expected_issuer": ISSUER})
            assert created.status_code == 200
            removed = api.request("DELETE", f"/users/{data.target}/external-identities/{created.json()['id']}", headers=headers,
                json={"confirm_email": f"{data.prefix}-target@example.com"})
            assert removed.status_code == 200
            with data.factory() as db:
                assert db.scalars(select(ExternalIdentity).where(ExternalIdentity.user_id == data.target)).all() == []
                assert db.get(User, data.target).session_version == 2
