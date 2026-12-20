"""An IAM write cannot retain authority through a completed revocation."""

import queue
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from app.models import AuditEvent, User
from sqlalchemy import event, select, text, update

pytest_plugins = ["security_contract_support"]


@pytest.mark.parametrize("kind", ["status", "approval", "profile"])
@pytest.mark.parametrize("change", ["session-version", "disabled", "sysadmin-role"])
def test_iam_write_denies_a_revocation_completed_while_target_is_locked(security_data, kind, change):
    data = security_data
    headers = data.credential("sysadmin")
    waiting = queue.Queue()

    def observe(connection, _cursor, statement, _parameters, _execution_context, _executemany):
        if "users" in statement and ("FOR UPDATE" in statement or "FOR NO KEY UPDATE" in statement or statement.lstrip().startswith("UPDATE ")):
            waiting.put(connection.connection.driver_connection.info.backend_pid)

    def request():
        with data.client() as api:
            if kind == "status":
                return api.patch(f"/users/{data.target}/status?is_active=false", headers=headers)
            if kind == "approval":
                return api.patch(f"/users/{data.target}/approval", headers=headers, json={"is_approved": False})
            return api.patch(f"/users/{data.target}", headers=headers, json={"is_sysadmin": True})

    with data.factory() as holder:
        holder.execute(select(User.id).where(User.id == data.target).with_for_update()).scalar_one()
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
                    pytest.fail("IAM request did not reach its target-row lock")
                values = {"session_version": 2} if change == "session-version" else (
                    {"is_active": False} if change == "disabled" else {"is_sysadmin": False})
                holder.execute(update(User).where(User.id == data.actor).values(**values))
                holder.commit()
                response = future.result(timeout=5)
        finally:
            holder.rollback()
            event.remove(data.engine, "before_cursor_execute", observe)
    assert response.status_code == (403 if change == "sysadmin-role" else 401), response.text
    with data.factory() as db:
        target = db.get(User, data.target)
        assert target.is_active and target.is_approved and not target.is_sysadmin
        assert db.scalars(select(AuditEvent).where(AuditEvent.action.in_(["USER_STATUS_UPDATED", "USER_APPROVAL_UPDATED", "USER_UPDATED"]))).all() == []
