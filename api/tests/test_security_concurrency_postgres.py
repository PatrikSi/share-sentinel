"""Real two-client refresh and last-administrator races; no mocked auth."""

import queue
import threading
from concurrent.futures import ThreadPoolExecutor

from app.deps import lock_project_mutation_actor
from app.enums import ProjectRole
from app.models import AuditEvent, CollectionSource, ProjectMember, RefreshToken, User
from app.security import make_access_token
from sqlalchemy import event, func, select, text

pytest_plugins = ["security_contract_support"]


def _race(one, two):
    barrier = threading.Barrier(2)

    def run(action):
        barrier.wait(timeout=2)
        return action()

    with ThreadPoolExecutor(max_workers=2) as executor:
        return [future.result(timeout=6) for future in [executor.submit(run, one), executor.submit(run, two)]]


def test_real_redis_postgres_refresh_consumption_has_exactly_one_winner(security_data, security_redis):
    data = security_data

    def refresh():
        with data.client() as api:
            return api.post("/auth/refresh", json={"refresh_token": data.refresh_raw})

    responses = _race(refresh, refresh)
    assert sorted(response.status_code for response in responses) == [200, 401]
    with data.factory() as db:
        rows = db.scalars(select(RefreshToken).where(RefreshToken.user_id == data.actor)).all()
        assert len(rows) == 2
        assert sum(row.revoked_at is None for row in rows) == 1
        assert db.get(RefreshToken, data.refresh).revoked_at is not None
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "TOKEN_REFRESHED")) == 1
    assert security_redis.ping()


def test_two_self_removals_cannot_remove_the_last_project_administrator(security_data):
    data = security_data
    actor = data.credential("admin")
    keeper = {"Authorization": "Bearer " + make_access_token(str(data.keeper), 1)}

    def remove(user, headers):
        with data.client() as api:
            return api.delete(f"/projects/{data.a.project}/members/{user}", headers=headers)

    responses = _race(lambda: remove(data.actor, actor), lambda: remove(data.keeper, keeper))
    assert sorted(response.status_code for response in responses) == [200, 400]
    with data.factory() as db:
        assert db.scalar(select(func.count()).select_from(ProjectMember).where(ProjectMember.project_id == data.a.project,
            ProjectMember.role == ProjectRole.ADMIN)) == 1
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "PROJECT_MEMBER_REMOVED")) == 1


def test_two_sysadmins_cannot_concurrently_disable_each_other(security_data):
    data = security_data
    actor = data.credential("sysadmin")
    keeper = {"Authorization": "Bearer " + make_access_token(str(data.keeper), 1)}

    def disable(user, headers):
        with data.client() as api:
            return api.patch(f"/users/{user}/status?is_active=false", headers=headers)

    responses = _race(lambda: disable(data.keeper, actor), lambda: disable(data.actor, keeper))
    assert sorted(response.status_code for response in responses) == [200, 401]
    with data.factory() as db:
        assert db.scalar(select(func.count()).select_from(User).where(User.is_sysadmin.is_(True),
            User.is_active.is_(True), User.is_approved.is_(True))) == 1
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "USER_STATUS_UPDATED")) == 1


def test_mutation_actor_locks_allow_concurrent_audit_foreign_key_reads(security_data):
    data = security_data
    headers = data.credential("admin")
    writer = data.factory()
    lock_project_mutation_actor(data.auth, writer, data.a.project, ProjectRole.ADMIN, "write:sources")
    executor = ThreadPoolExecutor(max_workers=1)

    def read():
        with data.client() as api:
            return api.get(f"/projects/{data.a.project}", headers=headers)

    try:
        # A FOR UPDATE actor lock would block this request's audit FK insert.
        response = executor.submit(read).result(timeout=2)
        assert response.status_code == 200
    finally:
        writer.rollback()
        writer.close()
        executor.shutdown(wait=True)


def test_same_actor_source_and_self_membership_writes_do_not_invert_identity_locks(security_data):
    data = security_data
    headers = data.credential("admin")
    actor_locked = threading.Event()
    release = threading.Event()
    waiting = queue.Queue()
    source_pid = []

    def after(connection, _cursor, statement, _parameters, _execution_context, _executemany):
        if "users" in statement and "FOR NO KEY UPDATE" in statement and not actor_locked.is_set():
            source_pid.append(connection.connection.driver_connection.info.backend_pid)
            actor_locked.set()
            assert release.wait(timeout=3), "bounded native race observation did not finish"

    def before(connection, _cursor, statement, _parameters, _execution_context, _executemany):
        pid = connection.connection.driver_connection.info.backend_pid
        if actor_locked.is_set() and pid not in source_pid and ("pg_advisory_xact_lock" in statement or
                ("project_members" in statement and "FOR NO KEY UPDATE" in statement)):
            waiting.put(pid)

    def source():
        with data.client() as api:
            return api.patch(f"/projects/{data.a.project}/sources/{data.a.source}", headers=headers,
                json={"expected_display_name": "ADMITTED source", "expected_enabled": True,
                    "expected_current_interval_seconds": None, "enabled": False})

    def membership():
        with data.client() as api:
            return api.post(f"/projects/{data.a.project}/members", headers=headers,
                json={"user_id": str(data.actor), "role": "viewer"})

    event.listen(data.engine, "after_cursor_execute", after)
    event.listen(data.engine, "before_cursor_execute", before)
    executor = ThreadPoolExecutor(max_workers=2)
    try:
        one = executor.submit(source)
        assert actor_locked.wait(timeout=2)
        two = executor.submit(membership)
        pid = waiting.get(timeout=2)
        # Wait until the competing request reaches its serialization boundary.
        import time
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            with data.engine.connect() as observer:
                if observer.execute(text("SELECT wait_event_type FROM pg_stat_activity WHERE pid=:pid"), {"pid": pid}).scalar() == "Lock":
                    break
            time.sleep(0.005)
        else:
            raise AssertionError("competing membership request did not reach a lock wait")
        # It must wait before taking a target member row, so the first writer
        # can finish its User -> Member authorization lock order without a cycle.
        with data.factory() as observer:
            observer.execute(select(ProjectMember.user_id).where(ProjectMember.project_id == data.a.project,
                ProjectMember.user_id == data.actor).with_for_update(nowait=True)).scalar_one()
            observer.rollback()
        release.set()
        assert one.result(timeout=5).status_code == 200
        assert two.result(timeout=5).status_code == 200
    finally:
        release.set()
        executor.shutdown(wait=True)
        event.remove(data.engine, "after_cursor_execute", after)
        event.remove(data.engine, "before_cursor_execute", before)
    with data.factory() as db:
        assert db.get(CollectionSource, data.a.source).enabled is False
        assert db.get(ProjectMember, {"project_id": data.a.project, "user_id": data.actor}).role == ProjectRole.VIEWER
