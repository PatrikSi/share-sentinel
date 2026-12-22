"""Native project selection, CSV contracts and audit after service extraction."""

import csv
import io
import json
from datetime import UTC, datetime

import pytest
from app.enums import RunStatus
from app.models import AuditEvent, Endpoint, Item, Resource, ScanRun
from app.routers import inventory
from sqlalchemy import String, cast, event, func, select

pytest_plugins = ["security_contract_support"]


@pytest.mark.parametrize("tab", ["items", "resources", "endpoints"])
def test_native_three_tab_exports_preserve_headers_single_page_query_audit_and_redis_release(
    security_data, security_redis, tab
):
    data = security_data
    headers = data.credential("viewer")
    with data.factory.begin() as db:
        for selected, label in [(data.a, "ADMITTED"), (data.b, "FOREIGN_PRIVATE")]:
            db.add(
                Item(
                    run_id=selected.run,
                    resource_id=selected.resource,
                    path=f"/{label}/item.txt",
                    name=f"{label} item.txt",
                    is_dir=False,
                )
            )
    selections = []

    def observe(_connection, _cursor, statement, _parameters, _execution_context, _executemany):
        if statement.lstrip().startswith("SELECT") and "scan_runs.status IN" in statement:
            selections.append(statement)

    guard = inventory.inventory_export_admission
    before = guard.active
    event.listen(data.engine, "before_cursor_execute", observe)
    try:
        with data.client() as api:
            response = api.get(
                f"/projects/{data.a.project}/inventory/export.csv",
                headers=headers,
                params={"tab": tab, "run_ids": str(data.a.run)},
            )
    finally:
        event.remove(data.engine, "before_cursor_execute", observe)
    assert response.status_code == 200 and "FOREIGN_PRIVATE" not in response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-share-sentinel-export-consistency"] == "high-watermark-bounded-live-non-snapshot"
    reader = csv.DictReader(io.StringIO(response.text))
    assert tuple(reader.fieldnames) == inventory.INVENTORY_EXPORT_COLUMNS[tab]
    rows = list(reader)
    assert len(rows) == 1 and rows[0]["run_id"] == str(data.a.run)
    assert len(selections) == 1 and "OFFSET" not in selections[0]
    assert guard.active == before
    with data.factory() as db:
        audits = db.scalars(
            select(AuditEvent).where(
                AuditEvent.actor_user_ref == data.actor,
                AuditEvent.action.in_(
                    ["PROJECT_INVENTORY_CSV_EXPORT_STARTED", "PROJECT_INVENTORY_CSV_EXPORT_COMPLETED"]
                ),
            )
        ).all()
        assert len(audits) == 2
        completed = next(row for row in audits if row.action.endswith("COMPLETED"))
        assert completed.actor_user_ref == data.actor and completed.project_ref == data.a.project
        assert completed.metadata_json["result_count"] == 1 and completed.metadata_json["batch_count"] == 1


@pytest.mark.parametrize("endpoint", ["stats", "extensions"])
@pytest.mark.parametrize("over_budget", [False, True])
def test_serialized_summary_budget_rejects_compressed_scope_before_json_hydration(
    security_data, monkeypatch, endpoint, over_budget
):
    data = security_data
    extensions = [{"ext": f".{index:04d}" + "x" * 200, "count": 1} for index in range(200)]
    aggregate = {
        "schema_version": 1,
        "state": "complete",
        "semantics": "active_normalized_items_v1",
        "generated_at": datetime.now(UTC).isoformat(),
        "items": 200,
        "files": 200,
        "directories": 0,
        "file_types": 200,
        "extensions": extensions,
        "extensions_materialized": 200,
        "extensions_truncated": False,
        "extension_limit": 2048,
    }
    summary = {"endpoints": 1, "resources": 1, "items": 200, "errors": 0, "_inventory_aggregate": aggregate}
    run_ids = []
    with data.factory.begin() as db:
        for index in range(3):
            run = ScanRun(
                project_id=data.a.project,
                name=f"Synthetic compressed summary {index}",
                status=RunStatus.COMPLETE,
                summary=summary,
            )
            db.add(run)
            db.flush()
            run_ids.append(run.id)
            host = Endpoint(run_id=run.id, endpoint_key=f"compressed-{index}", provider="smb")
            db.add(host)
            db.flush()
            resource = Resource(
                run_id=run.id,
                endpoint_id=host.id,
                provider="smb",
                resource_type="smb_share",
                name="Synthetic compressed scope",
                access_level="readable",
            )
            db.add(resource)
            db.flush()
            db.add_all(
                Item(
                    run_id=run.id,
                    resource_id=resource.id,
                    path=f"/{entry['ext']}",
                    name="file" + entry["ext"],
                    is_dir=False,
                )
                for entry in extensions
            )
    with data.factory() as db:
        stored, serialized = db.execute(
            select(
                func.sum(func.pg_column_size(ScanRun.summary)),
                func.sum(func.octet_length(cast(ScanRun.summary, String))),
            ).where(ScanRun.id.in_(run_ids))
        ).one()
    # Three ordinary200-extension summaries compress well; the lower test cap
    # must govern decoded JSON, not TOAST storage. No oversized JSON bomb.
    assert stored < 100_000 < serialized < 1024 * 1024
    budget = 100_000 if over_budget else int(serialized) + 1
    monkeypatch.setattr(inventory, "INVENTORY_AGGREGATE_SCOPE_MAX_BYTES", budget)
    hydrated = []
    projected = []

    def observe(_connection, _cursor, _statement, _parameters, execution_context, _executemany):
        query = getattr(getattr(execution_context, "compiled", None), "statement", None)
        names = {getattr(column, "name", None) for column in getattr(query, "selected_columns", [])}
        if {"inventory_aggregate", "estimated_items"} <= names:
            projected.append(True)
        for column in getattr(query, "selected_columns", []):
            if (
                getattr(column, "name", None) == "summary"
                and getattr(getattr(column, "table", None), "name", None) == "scan_runs"
            ):
                hydrated.append(True)

    headers = data.credential("viewer")
    event.listen(data.engine, "before_cursor_execute", observe)
    try:
        with data.client() as api:
            response = api.get(
                f"/projects/{data.a.project}/inventory/{endpoint}",
                headers=headers,
                params={"run_ids": ",".join(str(run_id) for run_id in run_ids)},
            )
    finally:
        event.remove(data.engine, "before_cursor_execute", observe)
    assert response.status_code == 200, response.text
    body = response.json()
    coverage = body["coverage"]
    assert not hydrated, "aggregate reads must not transfer whole summary JSON"
    assert bool(projected) is not over_budget, "projection must still follow the full serialized-byte admission"
    assert coverage["scope_summary_bytes"] == serialized
    assert coverage["scope_admitted"] is not over_budget
    assert coverage["counts_available"] is not over_budget
    if over_budget:
        assert coverage["state"] == "unavailable"
        assert "aggregate_scope_byte_limit_exceeded" in coverage["reason_codes"]
        if endpoint == "stats":
            assert body["items"] is body["files"] is body["directories"] is body["confirmed_items"] is None
        else:
            assert body["items"] == [] and body["counts_are_lower_bounds"]
    else:
        assert coverage["state"] == "complete" and coverage["extensions_complete"]
        assert len(projected) == 1
        if endpoint == "stats":
            assert body["items"] == body["files"] == body["confirmed_items"] == 600
        else:
            assert body["items"] and all(row["count"] == 3 for row in body["items"])


@pytest.mark.parametrize("status", [RunStatus.COMPLETE, RunStatus.INGESTING])
@pytest.mark.parametrize("shape", ["aggregate", "legacy", "array", "scalar", "null"])
def test_aggregate_projection_preserves_legacy_quality_and_project_run_scope(security_data, shape, status):
    data = security_data
    aggregate = {
        "schema_version": 1,
        "state": "complete",
        "semantics": "active_normalized_items_v1",
        "generated_at": datetime.now(UTC).isoformat(),
        "items": 2,
        "files": 2,
        "directories": 0,
        "file_types": 1,
        "extensions": [{"ext": ".txt", "count": 2}],
        "extensions_materialized": 1,
        "extensions_truncated": False,
        "extension_limit": 2048,
    }
    summaries = {
        "aggregate": {"_inventory_aggregate": aggregate, "items": 2, "unrelated_diagnostics": "CANARY" * 10_000},
        "legacy": {"items": 2, "unrelated_diagnostics": "CANARY" * 10_000},
        "array": ["not an object"],
        "scalar": 42,
        "null": None,
    }
    with data.factory.begin() as db:
        run = ScanRun(project_id=data.a.project, name="Synthetic aggregate projection", status=status,
                      summary=summaries[shape])
        db.add(run)
        db.flush()
        run_id = run.id
    service = inventory._listing_service()
    with data.factory() as db:
        # A foreign run ID must not contribute even when explicitly requested.
        selected = [run_id, data.b.run]
        original = db.execute(
            select(ScanRun.id, ScanRun.status, ScanRun.summary).where(
                ScanRun.project_id == data.a.project, ScanRun.id.in_(selected)
            )
        ).all()
        projected = service._inventory_scope_rows(db, data.a.project, selected)
    assert [row[0] for row in projected] == [run_id]
    assert service._inventory_aggregate_scope(projected) == service._inventory_aggregate_scope(original)
    assert "CANARY" not in json.dumps(projected[0][2])
    if shape in {"aggregate", "legacy"}:
        # A normal bounded diagnostic field should never cross the DB/API
        # boundary just to calculate inventory totals or extension facets.
        assert len(json.dumps(original[0][2])) > 50 * len(json.dumps(projected[0][2]))
