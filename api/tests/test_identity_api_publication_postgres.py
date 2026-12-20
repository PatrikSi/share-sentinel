"""Real second-connection publication races in disposable identity evidence."""

import queue
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from app import identity_contract as contract
from app.identity_models import IdentitySnapshot
from app.models import ApiToken, AuditEvent, ProjectMember, RefreshToken, ScanRun, User
from app.routers import identity_snapshots
from sqlalchemy import delete, event, select, text, update
from test_identity_api_postgres import request_identity, seed_permission, seed_snapshot

pytest_plugins = ["security_contract_support"]


@pytest.fixture
def identity_data(security_data):
    security_data.app.include_router(identity_snapshots.router)
    return security_data


def wait_for_lock(engine, pid):
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        with engine.connect() as observer:
            waiting = observer.execute(
                text("SELECT wait_event_type FROM pg_stat_activity WHERE pid=:pid"), {"pid": pid}
            ).scalar()
        if waiting == "Lock":
            return
        time.sleep(0.005)
    pytest.fail("identity request did not reach its actual PostgreSQL publication lock")


def at_publication(data, request, mutate):
    pid_queue = queue.Queue()

    def observe(connection, _cursor, statement, _parameters, _execution_context, _executemany):
        if "scan_runs" in statement and "FOR NO KEY UPDATE" in statement:
            pid_queue.put(connection.connection.driver_connection.info.backend_pid)

    executor = ThreadPoolExecutor(max_workers=1)
    with data.factory() as holder:
        holder.execute(select(ScanRun.id).where(ScanRun.id == data.a.run).with_for_update()).scalar_one()
        event.listen(data.engine, "before_cursor_execute", observe)
        try:
            future = executor.submit(request)
            wait_for_lock(data.engine, pid_queue.get(timeout=2))
            mutate(holder)
            holder.commit()
            return future.result(timeout=6)
        finally:
            holder.rollback()
            event.remove(data.engine, "before_cursor_execute", observe)
            executor.shutdown(wait=True)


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
        db.execute(
            update(RefreshToken)
            .where(RefreshToken.id == data.refresh)
            .values(expires_at=data.now - timedelta(seconds=1))
        )
    elif change == "membership-deleted":
        db.execute(
            delete(ProjectMember).where(ProjectMember.project_id == data.a.project, ProjectMember.user_id == data.actor)
        )
    elif change == "token-revoked":
        db.execute(update(ApiToken).where(ApiToken.user_id == data.actor).values(revoked_at=data.now))
    elif change == "token-expired":
        db.execute(
            update(ApiToken).where(ApiToken.user_id == data.actor).values(expires_at=data.now - timedelta(seconds=1))
        )
    elif change == "token-scopes":
        db.execute(update(ApiToken).where(ApiToken.user_id == data.actor).values(scopes=["read:runs"]))
    else:
        raise AssertionError(change)


@pytest.mark.parametrize("operation", ["list", "nodes", "edges", "paths", "explanation"])
@pytest.mark.parametrize(
    "change",
    [
        "session-version",
        "disabled",
        "unapproved",
        "refresh-revoked",
        "refresh-expired",
        "membership-deleted",
        "token-revoked",
        "token-expired",
        "token-scopes",
    ],
)
def test_final_publication_denies_revocation_committed_after_initial_authorization(identity_data, operation, change):
    data = identity_data
    snapshot = seed_snapshot(data)
    if operation == "explanation":
        seed_permission(data, snapshot)
    headers = data.credential("reader-token" if change.startswith("token-") else "viewer")

    def request():
        with data.client() as api:
            return request_identity(api, data, snapshot, operation, headers)

    response = at_publication(data, request, lambda db: revoke(data, db, change))
    assert response.status_code == (403 if change in {"membership-deleted", "token-scopes"} else 401), response.text
    assert response.headers["cache-control"] == "private, no-store"
    assert all(value not in response.text for value in ["Synthetic subject", "items", "direct_entries"])
    with data.factory() as db:
        assert db.scalars(select(AuditEvent).where(AuditEvent.actor_user_id == data.actor)).all() == []


@pytest.mark.parametrize(
    "change", ["artifact", "digest", "consumer-state", "feature", "tenant", "cloud", "nested-cloud"]
)
def test_evidence_revision_or_binding_scope_change_during_analysis_requires_reload(identity_data, change):
    data = identity_data
    snapshot = seed_snapshot(data)
    headers = data.credential("viewer")

    def mutate(db):
        if change in {"digest", "consumer-state"}:
            row = db.get(IdentitySnapshot, snapshot.id)
            if change == "digest":
                row.digest = "a" * 64
            else:
                row.consumer_errors += 1
        else:
            row = db.get(ScanRun, data.a.run)
            if change == "artifact":
                row.artifact_key = "synthetic/new-artifact.ndjson"
                row.artifact_sha256 = "a" * 64
            elif change == "feature":
                row.collection_context = {**row.collection_context, "artifact_features": []}
            elif change in {"tenant", "cloud"}:
                row.collection_context = {
                    **row.collection_context,
                    "tenant_id" if change == "tenant" else "cloud": "99999999-9999-4999-8999-999999999999"
                    if change == "tenant"
                    else "china",
                }
            else:
                row.collection_context = {
                    **row.collection_context,
                    "metadata": {
                        **row.collection_context["metadata"],
                        "collection": {"target_scope": {"graph_cloud": "china"}},
                    },
                }
        db.flush()

    def request():
        with data.client() as api:
            return request_identity(api, data, snapshot, "nodes", headers)

    response = at_publication(data, request, mutate)
    assert response.status_code == 409 and response.json()["detail"]["code"] == "IDENTITY_EVIDENCE_CHANGED"
    assert "items" not in response.json()
    with data.factory() as db:
        assert db.scalars(select(AuditEvent).where(AuditEvent.actor_user_id == data.actor)).all() == []


def test_expiry_crossing_the_real_publication_wait_is_unknown_at_release(identity_data):
    data = identity_data
    snapshot = seed_snapshot(data, provider="windows_sid", graph=False, expiry_seconds=2)
    headers = data.credential("viewer")
    expires = contract.timestamp(snapshot.header["expires_at"])

    def mutate(_db):
        # A real bounded clock transition while the request waits for the
        # second connection; this is not a mocked freshness calculation.
        time.sleep(max(0, (expires - datetime.now(UTC)).total_seconds()) + 0.02)

    def request():
        with data.client() as api:
            return request_identity(api, data, snapshot, "paths", headers)

    response = at_publication(data, request, mutate)
    assert response.status_code == 200 and response.json()["state"] == "unknown", response.text
    assert response.json()["snapshot"]["freshness"] == "stale"
    assert "membership_snapshot_not_fresh" in response.json()["limitations"]
