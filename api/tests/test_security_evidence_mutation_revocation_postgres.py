"""Saved views, run lifecycle and comparison admission use fresh authority."""

import queue
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from app.deps import get_auth_context
from app.enums import ProjectRole
from app.locking import advisory_xact_lock, lock_project_admin_guard
from app.models import (
    ApiToken,
    AuditEvent,
    ProjectMember,
    RefreshToken,
    RunComparison,
    SavedInvestigation,
    ScanRun,
    User,
)
from app.routers import comparisons, runs
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import event, select, text, update
from starlette.requests import Request

pytest_plugins = ["security_contract_support"]
OPERATIONS = ["saved-create", "saved-update", "saved-delete", "run-create", "run-delete", "artifact-publish", "comparison-create", "comparison-retry"]


CASES = [(kind, change) for kind in OPERATIONS for change in ("session-version", "refresh-revoked", "role")]
CASES += [(kind, change) for kind in OPERATIONS if not kind.startswith("saved-") for change in ("token-revoked", "scope")]


@pytest.mark.parametrize(("kind", "change"), CASES)
def test_evidence_mutation_does_not_publish_after_revocation_during_wait(security_data, monkeypatch, kind, change):
    data = security_data
    headers = data.credential("admin-token" if change in {"token-revoked", "scope"} else "admin")
    request_scope = Request({"type": "http", "method": "POST", "path": "/synthetic-publication", "headers": []})
    with data.factory() as db:
        auth = get_auth_context(request_scope, HTTPAuthorizationCredentials(scheme="Bearer",
            credentials=headers["Authorization"].removeprefix("Bearer ")), db)
    with data.factory.begin() as db:
        saved = SavedInvestigation(project_id=data.a.project, created_by_user_id=data.actor, name="Synthetic original saved view",
            target_tab="resources", query_text="", definition_json={}, definition_schema_version=1, definition_size_bytes=2)
        db.add(saved)
        comparison = db.get(RunComparison, data.a.comparison)
        baseline_id = comparison.baseline_run_id
        if kind == "comparison-retry":
            comparison.state = "failed"
            comparison.algorithm_version = comparisons.ALGORITHM_VERSION
            comparison.options_hash = comparisons.DEFAULT_OPTIONS_HASH
        if kind == "artifact-publish":
            db.get(ScanRun, data.a.run).status = "PENDING_UPLOAD"
            monkeypatch.setattr(runs, "_delete_artifact_quietly", lambda _key: None)
        db.flush()
        saved_id, stamp = saved.id, saved.updated_at.isoformat()

    def snapshot():
        with data.factory() as db:
            return (db.execute(select(ScanRun.id, ScanRun.name, ScanRun.status, ScanRun.artifact_key, ScanRun.artifact_sha256).where(ScanRun.project_id == data.a.project).order_by(ScanRun.id)).all(),
                db.execute(select(SavedInvestigation.id, SavedInvestigation.name).where(SavedInvestigation.project_id == data.a.project).order_by(SavedInvestigation.id)).all(),
                db.execute(select(RunComparison.id, RunComparison.state).where(RunComparison.project_id == data.a.project).order_by(RunComparison.id)).all())
    before = snapshot()
    waiting = queue.Queue()
    advisory = kind in {"saved-create", "run-create", "comparison-create"}
    target_table = "saved_investigations" if kind.startswith("saved-") else (
        "scan_runs" if kind.startswith("run-") or kind == "artifact-publish" else "run_comparisons")

    def observe(connection, _cursor, statement, _parameters, _context, _many):
        if ((advisory and "pg_advisory_xact_lock" in statement) or (target_table in statement and
                ("FOR UPDATE" in statement or "FOR NO KEY UPDATE" in statement or statement.lstrip().startswith(("UPDATE ", "DELETE "))))):
            waiting.put(connection.connection.driver_connection.info.backend_pid)

    def request():
        if kind == "artifact-publish":
            try:
                runs._commit_uploaded_artifact(data.a.project, data.a.run, auth,
                    f"projects/{data.a.project}/runs/{data.a.run}/synthetic-unselected.ndjson", 20, "a" * 64,
                    "application/x-ndjson", 1, {})
            except HTTPException as error:
                return SimpleNamespace(status_code=error.status_code)
            return SimpleNamespace(status_code=200)
        prefix = f"/projects/{data.a.project}"
        with data.client() as api:
            if kind == "saved-create":
                return api.post(prefix + "/inventory/investigations", headers=headers,
                    json={"name": "Synthetic new saved view", "target_tab": "resources", "definition": {}})
            if kind == "saved-update":
                return api.patch(prefix + f"/inventory/investigations/{saved_id}", headers=headers,
                    json={"expected_updated_at": stamp, "name": "Unauthorized new saved name"})
            if kind == "saved-delete":
                return api.delete(prefix + f"/inventory/investigations/{saved_id}", headers=headers, params={"expected_updated_at": stamp})
            if kind == "run-create":
                return api.post(prefix + "/runs", headers=headers, json={"name": "Unauthorized new run"})
            if kind == "run-delete":
                return api.delete(prefix + f"/runs/{data.a.run}", headers=headers)
            if kind == "comparison-create":
                return api.post(prefix + "/comparisons", headers=headers,
                    json={"baseline_run_id": str(baseline_id), "current_run_id": str(data.a.run)})
            return api.post(prefix + f"/comparisons/{data.a.comparison}/retry", headers=headers)

    with data.factory() as holder:
        if kind == "saved-create":
            advisory_xact_lock(holder, "share-sentinel", f"saved-investigations:{data.a.project}")
        elif kind == "run-create":
            lock_project_admin_guard(holder, data.a.project)
        elif kind == "comparison-create":
            holder.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": data.a.project.int % (2**63 - 1)})
        else:
            model, identity = (SavedInvestigation, saved_id) if kind.startswith("saved-") else (
                (ScanRun, data.a.run) if kind in {"run-delete", "artifact-publish"} else (RunComparison, data.a.comparison))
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
                    pytest.fail("evidence mutation did not reach its admission/target wait")
                if change == "session-version":
                    holder.execute(update(User).where(User.id == data.actor).values(session_version=2))
                elif change == "refresh-revoked":
                    holder.execute(update(RefreshToken).where(RefreshToken.id == data.refresh).values(revoked_at=data.now))
                elif change == "role":
                    holder.execute(update(ProjectMember).where(ProjectMember.project_id == data.a.project,
                        ProjectMember.user_id == data.actor).values(role=ProjectRole.VIEWER))
                elif change == "token-revoked":
                    holder.execute(update(ApiToken).where(ApiToken.id == auth.token_id).values(revoked_at=data.now))
                else:
                    holder.execute(update(ApiToken).where(ApiToken.id == auth.token_id).values(scopes=["read:projects"]))
                holder.commit()
                response = future.result(timeout=5)
        finally:
            holder.rollback()
            event.remove(data.engine, "before_cursor_execute", observe)
    assert response.status_code == (403 if change in {"role", "scope"} else 401), response.status_code
    assert snapshot() == before
    with data.factory() as db:
        assert not db.scalars(select(AuditEvent).where(AuditEvent.actor_user_id == data.actor)).all()
