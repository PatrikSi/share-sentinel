"""Project membership edits recheck an actor after waiting on another member."""

import queue
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from app.models import AuditEvent, ProjectMember, User
from sqlalchemy import event, select, text, update

pytest_plugins = ["security_contract_support"]


@pytest.mark.parametrize("kind", ["id", "email", "remove"])
@pytest.mark.parametrize("change", ["session-version", "member-role"])
def test_member_mutation_denies_revocation_completed_during_target_wait(security_data, kind, change):
    data = security_data
    headers = data.credential("admin")
    waiting = queue.Queue()

    def observe(connection, _cursor, statement, _parameters, _execution_context, _executemany):
        if "project_members" in statement and ("FOR UPDATE" in statement or "FOR NO KEY UPDATE" in statement
                or statement.lstrip().startswith(("UPDATE ", "DELETE FROM "))):
            waiting.put(connection.connection.driver_connection.info.backend_pid)

    def request():
        with data.client() as api:
            prefix = f"/projects/{data.a.project}/members"
            if kind == "remove":
                return api.delete(prefix + f"/{data.target}", headers=headers)
            body = {"role": "operator"}
            if kind == "email":
                return api.post(prefix + "/by-email", headers=headers, json={**body, "email": f"{data.prefix}-target@example.com"})
            return api.post(prefix, headers=headers, json={**body, "user_id": str(data.target)})

    with data.factory() as holder:
        holder.execute(select(ProjectMember.user_id).where(ProjectMember.project_id == data.a.project,
            ProjectMember.user_id == data.target).with_for_update()).scalar_one()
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
                    pytest.fail("member mutation did not reach its target-row wait")
                if change == "session-version":
                    holder.execute(update(User).where(User.id == data.actor).values(session_version=2))
                else:
                    holder.execute(update(ProjectMember).where(ProjectMember.project_id == data.a.project,
                        ProjectMember.user_id == data.actor).values(role="viewer"))
                holder.commit()
                response = future.result(timeout=5)
        finally:
            holder.rollback()
            event.remove(data.engine, "before_cursor_execute", observe)
    assert response.status_code == (401 if change == "session-version" else 403), response.text
    with data.factory() as db:
        assert db.get(ProjectMember, {"project_id": data.a.project, "user_id": data.target}).role.value == "viewer"
        assert db.scalars(select(AuditEvent).where(AuditEvent.action.in_(["PROJECT_MEMBER_UPSERT", "PROJECT_MEMBER_REMOVED"]))).all() == []
