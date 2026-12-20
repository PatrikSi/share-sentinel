"""Session revocation also applies to personal credential/profile writes."""

import queue
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from app.enums import ProjectRole, UITheme
from app.models import ApiToken, AuditEvent, RefreshToken, User
from app.security import hash_external_token, hash_password, verify_password
from app.token_scopes import default_scopes_for_project_role
from sqlalchemy import event, select, text, update

pytest_plugins = ["security_contract_support"]
CURRENT = "OnlySyntheticCurrentPassword123!"


@pytest.mark.parametrize("kind", ["token-revoke", "theme", "password"])
@pytest.mark.parametrize("change", ["session-version", "refresh-revoked"])
def test_personal_write_rechecks_session_after_target_wait(security_data, kind, change):
    data = security_data
    headers = data.credential("admin")
    with data.factory.begin() as db:
        db.get(User, data.actor).password_hash = hash_password(CURRENT)
        token = ApiToken(user_id=data.actor, project_id=data.a.project, name="Synthetic revocation target",
            role=ProjectRole.VIEWER, scopes=default_scopes_for_project_role(ProjectRole.VIEWER),
            token_hash=hash_external_token("synthetic-target-" + uuid.uuid4().hex), expires_at=data.now + timedelta(hours=1))
        db.add(token)
        db.flush()
        token_id = token.id
    model, identity = (ApiToken, token_id) if kind == "token-revoke" else (User, data.actor)
    waiting = queue.Queue()

    def observe(connection, _cursor, statement, _parameters, _execution_context, _executemany):
        if model.__tablename__ in statement and ("FOR UPDATE" in statement or "FOR NO KEY UPDATE" in statement or statement.lstrip().startswith("UPDATE ")):
            waiting.put(connection.connection.driver_connection.info.backend_pid)

    def request():
        with data.client() as api:
            if kind == "token-revoke":
                return api.delete(f"/auth/api-tokens/{token_id}", headers=headers)
            if kind == "theme":
                return api.patch("/auth/me/theme", headers=headers, json={"ui_theme": "dark"})
            return api.post("/auth/change-password", headers=headers,
                json={"current_password": CURRENT, "new_password": "OnlySyntheticReplacementPassword123!"})

    with data.factory() as holder:
        holder.execute(select(model.id).where(model.id == identity).with_for_update()).scalar_one()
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
                    pytest.fail("personal mutation did not reach a target wait")
                if change == "session-version":
                    holder.execute(update(User).where(User.id == data.actor).values(session_version=2))
                else:
                    holder.execute(update(RefreshToken).where(RefreshToken.id == data.refresh).values(revoked_at=data.now))
                holder.commit()
                response = future.result(timeout=5)
        finally:
            holder.rollback()
            event.remove(data.engine, "before_cursor_execute", observe)
    assert response.status_code == 401, response.status_code
    with data.factory() as db:
        user = db.get(User, data.actor)
        assert verify_password(CURRENT, user.password_hash)
        assert user.ui_theme == UITheme.SYSTEM
        assert db.get(ApiToken, token_id).revoked_at is None
        assert db.scalars(select(AuditEvent).where(AuditEvent.action.in_(["PASSWORD_CHANGED", "API_TOKEN_REVOKED"]))).all() == []


def test_current_session_can_change_theme_and_password_without_bypassing_reauthentication(security_data, security_redis):
    data = security_data
    headers = data.credential("admin")
    with data.factory.begin() as db:
        db.get(User, data.actor).password_hash = hash_password(CURRENT)
    with data.client() as api:
        theme = api.patch("/auth/me/theme", headers=headers, json={"ui_theme": "dark"})
        assert theme.status_code == 200 and theme.json()["ui_theme"] == "dark"
        changed = api.post("/auth/change-password", headers=headers,
            json={"current_password": CURRENT, "new_password": "OnlySyntheticReplacementPassword123!"})
        assert changed.status_code == 200
        assert api.get("/auth/me", headers=headers).status_code == 401
        login = api.post("/auth/login", json={"email": f"{data.prefix}-actor@example.com",
            "password": "OnlySyntheticReplacementPassword123!"})
        assert login.status_code == 200
    with data.factory() as db:
        user = db.get(User, data.actor)
        assert user.session_version == 2 and user.ui_theme == UITheme.DARK
        assert not verify_password(CURRENT, user.password_hash)
