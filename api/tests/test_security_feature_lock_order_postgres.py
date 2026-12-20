"""Cross-feature actor/admin guards settle without target-lock inversion."""

import queue
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from app.enums import ProjectRole
from app.models import CollectionSource, ProjectMember
from app.notification_models import NotificationDestination
from sqlalchemy import event, select, text

pytest_plugins = ["security_contract_support"]


def _wait_for_lock(engine, pid):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        with engine.connect() as observer:
            if observer.execute(text("SELECT wait_event_type FROM pg_stat_activity WHERE pid=:pid"), {"pid": pid}).scalar() == "Lock":
                return
        time.sleep(0.005)
    pytest.fail("competing transaction did not reach its expected lock wait")


@pytest.mark.parametrize("feature", ["policy", "notification"])
def test_source_feature_and_self_demotion_guards_settle_in_order(security_data, security_redis, feature):
    data = security_data
    headers = data.credential("admin")
    destination_id = uuid.uuid4()
    if feature == "notification":
        with data.factory.begin() as db:
            # Changing enabled does not decrypt or contact this synthetic target.
            db.add(NotificationDestination(id=destination_id, project_id=data.a.project, label="Synthetic disabled target",
                kind="email", target_ciphertext="synthetic-not-used", target_hint="synthetic@example.com", enabled=False))
    locked = threading.Event()
    release = threading.Event()
    source_pid = []
    feature_pid = []
    feature_wait = queue.Queue()
    membership_wait = queue.Queue()

    def after(connection, _cursor, statement, _parameters, _context, _many):
        if "users" in statement and "FOR NO KEY UPDATE" in statement and not locked.is_set():
            source_pid.append(connection.connection.driver_connection.info.backend_pid)
            locked.set()
            assert release.wait(timeout=4), "bounded interleaving observation did not finish"

    def before(connection, _cursor, statement, _parameters, _context, _many):
        pid = connection.connection.driver_connection.info.backend_pid
        if not locked.is_set() or pid in source_pid:
            return
        if "users" in statement and "FOR UPDATE" in statement:
            feature_pid.append(pid)
            feature_wait.put(pid)
        if feature_pid and pid not in feature_pid and "pg_advisory_xact_lock" in statement:
            membership_wait.put(pid)

    def source():
        with data.client() as api:
            return api.patch(f"/projects/{data.a.project}/sources/{data.a.source}", headers=headers,
                json={"expected_display_name": "ADMITTED source", "expected_enabled": True,
                    "expected_current_interval_seconds": None, "enabled": False})

    def configure():
        with data.client() as api:
            if feature == "policy":
                return api.put(f"/projects/{data.a.project}/policy-configuration", headers=headers,
                    json={"expected_revision": 0, "policies": []})
            return api.patch(f"/projects/{data.a.project}/notifications/destinations/{destination_id}", headers=headers,
                json={"expected_revision": 1, "enabled": False})

    def demote():
        with data.client() as api:
            return api.post(f"/projects/{data.a.project}/members", headers=headers,
                json={"user_id": str(data.actor), "role": "viewer"})

    event.listen(data.engine, "after_cursor_execute", after)
    event.listen(data.engine, "before_cursor_execute", before)
    executor = ThreadPoolExecutor(max_workers=3)
    try:
        one = executor.submit(source)
        assert locked.wait(timeout=2)
        two = executor.submit(configure)
        _wait_for_lock(data.engine, feature_wait.get(timeout=2))
        three = executor.submit(demote)
        _wait_for_lock(data.engine, membership_wait.get(timeout=2))
        # Membership must wait before taking its target row; otherwise source's
        # User -> Member guard and feature's project guard can form a cycle.
        with data.factory() as db:
            db.execute(select(ProjectMember.user_id).where(ProjectMember.project_id == data.a.project,
                ProjectMember.user_id == data.actor).with_for_update(nowait=True)).scalar_one()
        release.set()
        assert [future.result(timeout=5).status_code for future in (one, two, three)] == [200, 200, 200]
    finally:
        release.set()
        executor.shutdown(wait=True)
        event.remove(data.engine, "after_cursor_execute", after)
        event.remove(data.engine, "before_cursor_execute", before)
    with data.factory() as db:
        assert db.get(CollectionSource, data.a.source).enabled is False
        assert db.get(ProjectMember, {"project_id": data.a.project, "user_id": data.actor}).role == ProjectRole.VIEWER
