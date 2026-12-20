"""Actor/role/scope matrix for saved views, runs and comparison mutations."""

import pytest
from app.models import RunComparison, SavedInvestigation, ScanRun
from app.routers import comparisons
from sqlalchemy import select

pytest_plugins = ["security_contract_support"]
ACTORS = ["anonymous", "disabled", "disabled-token", "unapproved", "unapproved-token", "revoked-session",
    "expired-session", "stale-session", "revoked-token", "expired-token", "outsider", "viewer", "operator", "admin",
    "reader-token", "operator-token", "admin-token", "wrong-scope-token", "sysadmin"]
OPERATIONS = ["saved-create", "saved-update", "saved-delete", "run-create", "run-delete", "comparison-create", "comparison-retry"]


def _expected(actor, kind):
    if actor in {"anonymous", "disabled", "disabled-token", "revoked-session", "expired-session", "stale-session", "revoked-token", "expired-token"}:
        return 401
    if actor in {"unapproved", "unapproved-token", "outsider", "viewer", "reader-token", "wrong-scope-token", "sysadmin"}:
        return 403
    if kind.startswith("saved-"):
        return 200 if actor in {"operator", "admin"} else 403
    if kind == "run-delete":
        return 200 if actor in {"admin", "admin-token"} else 403
    return 202 if kind.startswith("comparison-") else 200


def _snapshot(data):
    with data.factory() as db:
        return (db.execute(select(ScanRun.id, ScanRun.name, ScanRun.status).order_by(ScanRun.id)).all(),
            db.execute(select(SavedInvestigation.id, SavedInvestigation.name).order_by(SavedInvestigation.id)).all(),
            db.execute(select(RunComparison.id, RunComparison.state).order_by(RunComparison.id)).all())


def _seed(data, kind, *, foreign=False):
    subject = data.b if foreign else data.a
    with data.factory.begin() as db:
        saved = SavedInvestigation(project_id=subject.project, created_by_user_id=data.actor, name="Synthetic shared saved view",
            target_tab="resources", query_text="", definition_json={}, definition_schema_version=1, definition_size_bytes=2)
        db.add(saved)
        comparison = db.get(RunComparison, subject.comparison)
        if kind == "comparison-retry":
            comparison.state = "failed"
            comparison.algorithm_version = comparisons.ALGORITHM_VERSION
            comparison.options_hash = comparisons.DEFAULT_OPTIONS_HASH
        db.flush()
        return saved.id, saved.updated_at.isoformat(), comparison.baseline_run_id


def _request(api, data, headers, kind, seeded, *, foreign=False):
    saved, stamp, baseline = seeded
    subject = data.b if foreign else data.a
    prefix = f"/projects/{data.a.project}"
    if kind == "saved-create":
        return api.post(prefix + "/inventory/investigations", headers=headers,
            json={"name": "Synthetic admitted view", "target_tab": "resources", "definition": {}})
    if kind == "saved-update":
        return api.patch(prefix + f"/inventory/investigations/{saved}", headers=headers,
            json={"expected_updated_at": stamp, "name": "Synthetic admitted rename"})
    if kind == "saved-delete":
        return api.delete(prefix + f"/inventory/investigations/{saved}", headers=headers, params={"expected_updated_at": stamp})
    if kind == "run-create":
        return api.post(prefix + "/runs", headers=headers, json={"name": "Synthetic admitted run"})
    if kind == "run-delete":
        return api.delete(prefix + f"/runs/{subject.run}", headers=headers)
    if kind == "comparison-create":
        return api.post(prefix + "/comparisons", headers=headers,
            json={"baseline_run_id": str(baseline), "current_run_id": str(subject.run)})
    return api.post(prefix + f"/comparisons/{subject.comparison}/retry", headers=headers)


@pytest.mark.parametrize("actor", ACTORS)
@pytest.mark.parametrize("kind", OPERATIONS)
def test_native_evidence_mutation_actor_matrix_preserves_denial_and_positive_controls(security_data, actor, kind):
    data = security_data
    headers = data.credential(actor)
    seeded = _seed(data, kind)
    before = _snapshot(data)
    with data.client() as api:
        response = _request(api, data, headers, kind, seeded)
    expected = _expected(actor, kind)
    assert response.status_code == expected
    assert "FOREIGN_PRIVATE" not in response.text
    if expected >= 400:
        assert _snapshot(data) == before
        assert response.headers["cache-control"] == "private, no-store"
    else:
        assert _snapshot(data) != before


@pytest.mark.parametrize("kind", ["saved-update", "saved-delete", "run-delete", "comparison-create", "comparison-retry"])
def test_foreign_evidence_mutation_ids_cannot_be_relabelled_into_admitted_project(security_data, kind):
    data = security_data
    headers = data.credential("admin")
    seeded = _seed(data, kind, foreign=True)
    before = _snapshot(data)
    with data.client() as api:
        response = _request(api, data, headers, kind, seeded, foreign=True)
    assert response.status_code == 404
    assert _snapshot(data) == before and "FOREIGN_PRIVATE" not in response.text
