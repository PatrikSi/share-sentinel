"""Ordered revocation/real row-lock races in the synthetic security schema."""

import queue
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from app.models import ApiToken, AuditEvent, CollectionSource, Finding, ProjectMember, RefreshToken, User
from sqlalchemy import event, select, text, update

pytest_plugins = ["security_contract_support"]


def wait_for_lock(engine, pid):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        with engine.connect() as observer:
            waiting = observer.execute(text("SELECT wait_event_type FROM pg_stat_activity WHERE pid=:pid"), {"pid": pid}).scalar()
        if waiting == "Lock":
            return
        time.sleep(0.005)
    pytest.fail("synthetic request never reached its expected row-lock boundary")


def revoke(data, db, change):
    if change == "session-version":
        db.execute(update(User).where(User.id == data.actor).values(session_version=2))
    elif change == "disabled":
        db.execute(update(User).where(User.id == data.actor).values(is_active=False))
    elif change == "unapproved":
        db.execute(update(User).where(User.id == data.actor).values(is_approved=False))
    elif change == "refresh-revoked":
        db.execute(update(RefreshToken).where(RefreshToken.id == data.refresh).values(revoked_at=data.now))
    elif change == "refresh-expired":
        db.execute(update(RefreshToken).where(RefreshToken.id == data.refresh).values(expires_at=data.now - timedelta(seconds=1)))
    elif change == "member-role":
        db.execute(update(ProjectMember).where(ProjectMember.project_id == data.a.project,
            ProjectMember.user_id == data.actor).values(role="viewer"))
    elif change == "token-revoked":
        db.execute(update(ApiToken).where(ApiToken.user_id == data.actor).values(revoked_at=data.now))
    elif change == "token-expired":
        db.execute(update(ApiToken).where(ApiToken.user_id == data.actor).values(expires_at=data.now - timedelta(seconds=1)))
    elif change == "token-scopes":
        db.execute(update(ApiToken).where(ApiToken.user_id == data.actor).values(scopes=["read:*"]))
    else:
        raise AssertionError(change)


@pytest.mark.parametrize("kind", ["source", "finding", "bulk-findings"])
@pytest.mark.parametrize("change", ["session-version", "disabled", "unapproved", "refresh-revoked", "refresh-expired",
    "member-role", "token-revoked", "token-expired", "token-scopes"])
def test_mutation_denies_revocation_that_completes_during_target_lock_wait(security_data, kind, change):
    data = security_data
    headers = data.credential("admin-token" if change.startswith("token-") else "admin")
    model, identity = (CollectionSource, data.a.source) if kind == "source" else (Finding, data.a.finding)
    pid_queue = queue.Queue()

    def observe(connection, _cursor, statement, _parameters, _execution_context, _executemany):
        if model.__tablename__ in statement and "FOR UPDATE" in statement:
            pid_queue.put(connection.connection.driver_connection.info.backend_pid)

    def request():
        prefix = f"/projects/{data.a.project}"
        with data.client() as api:
            if kind == "source":
                return api.patch(prefix + f"/sources/{data.a.source}", headers=headers,
                    json={"expected_display_name": "ADMITTED source", "expected_enabled": True,
                          "expected_current_interval_seconds": None, "enabled": False})
            if kind == "finding":
                return api.patch(prefix + f"/findings/{data.a.finding}", headers=headers, json={"revision": 1, "status": "acknowledged"})
            return api.post(prefix + "/findings/bulk", headers=headers,
                json={"finding_ids": [str(data.a.finding)], "expected_revisions": {str(data.a.finding): 1}, "status": "acknowledged"})

    with data.factory() as holder:
        holder.execute(select(model.id).where(model.id == identity).with_for_update()).scalar_one()
        event.listen(data.engine, "before_cursor_execute", observe)
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(request)
                wait_for_lock(data.engine, pid_queue.get(timeout=2))
                revoke(data, holder, change)
                holder.commit()
                response = future.result(timeout=5)
        finally:
            holder.rollback()
            event.remove(data.engine, "before_cursor_execute", observe)
    assert response.status_code == (403 if change in {"member-role", "token-scopes"} else 401), response.text
    with data.factory() as db:
        assert db.get(CollectionSource, data.a.source).enabled is True
        finding = db.get(Finding, data.a.finding)
        assert finding.status == "open" and finding.revision == 1
        audits = db.scalars(select(AuditEvent).where(AuditEvent.action.in_(["COLLECTION_SOURCE_UPDATED", "FINDING_UPDATED", "FINDING_BULK_UPDATED"]))).all()
        assert audits == []
