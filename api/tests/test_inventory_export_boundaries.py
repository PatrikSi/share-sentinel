"""Lease ownership immediately after admission and actual CSV byte budgets."""

import uuid
from types import SimpleNamespace

import pytest
from app.models import ApiToken, Project, User
from app.services.inventory_export import InventoryExportService, _csv_record_bytes, _inventory_export_record


@pytest.mark.parametrize("failed_lookup", [1, 2, 3])
def test_owned_lease_releases_once_when_any_attribution_lookup_fails(failed_lookup):
    released, calls, audited = [], [], []
    lease = SimpleNamespace(release=lambda: released.append(True))
    runtime = SimpleNamespace(
        require_project_role=lambda *_args: None,
        check_rate_limit=lambda *_args: None,
        admission=SimpleNamespace(acquire=lambda _export_id: lease),
        audit_read=lambda *_args, **_kwargs: audited.append("started"),
        terminal_audit=lambda **_kwargs: audited.append("terminal"),
    )

    def get(model, _identifier):
        calls.append(model)
        if len(calls) == failed_lookup:
            raise RuntimeError("synthetic attribution database failure")
        return SimpleNamespace(email="fixture@example.test", name="Synthetic scope")

    auth = SimpleNamespace(user_id=uuid.uuid4(), token_id=uuid.uuid4())
    with pytest.raises(RuntimeError, match="synthetic attribution database failure"):
        InventoryExportService(runtime).response(
            uuid.uuid4(), None, "items", None, None, False, SimpleNamespace(get=get), auth
        )
    assert calls == [User, ApiToken, Project][:failed_lookup]
    assert released == [True] and audited == []


def test_empty_stream_header_obeys_runtime_budget_and_has_one_completed_terminal():
    audits = []
    runtime = SimpleNamespace(batch_size=100, chunk_bytes=8, terminal_audit=lambda **kwargs: audits.append(kwargs))
    chunks = list(
        InventoryExportService(runtime).stream(
            project_id=uuid.uuid4(),
            tab="items",
            run_ids=[],
            query_groups=[],
            include_deleted=False,
            high_watermark=0,
            first_batch=[],
            export_id=str(uuid.uuid4()),
            auth=None,
            request_metadata={},
            scope_metadata={},
        )
    )
    assert chunks and all(0 < len(chunk) <= 8 for chunk in chunks)
    assert b"".join(chunks).startswith(b"id,run_id,run_name,")
    assert [row["action"] for row in audits] == ["PROJECT_INVENTORY_CSV_EXPORT_COMPLETED"]
    assert audits[0]["metadata"]["result_count"] == audits[0]["metadata"]["batch_count"] == 0


def endpoint_row(identifier, label):
    return SimpleNamespace(
        id=identifier,
        run_id=uuid.UUID("11111111-1111-4111-8111-111111111111"),
        run_name="Synthetic run",
        endpoint_key=label,
        ip=None,
        hostname=label,
        domain=None,
        smb_signing=None,
        provider="smb",
        provider_metadata={},
        resource_count=0,
        item_count=0,
    )


@pytest.mark.parametrize("budget", [1, 8, 29])
def test_first_and_later_batch_records_obey_the_same_runtime_byte_budget(budget):
    first, second = endpoint_row(9, 'FIRST,row\nwith quotes"'), endpoint_row(7, 'LATER,row\nwith quotes"')
    calls, audits = [], []

    def load(*_args, **kwargs):
        calls.append(kwargs["after_id"])
        return [second] if kwargs["after_id"] == first.id else []

    runtime = SimpleNamespace(
        batch_size=1, chunk_bytes=budget, load_batch=load, terminal_audit=lambda **kwargs: audits.append(kwargs)
    )
    stream = InventoryExportService(runtime).stream(
        project_id=uuid.uuid4(),
        tab="endpoints",
        run_ids=[],
        query_groups=[],
        include_deleted=False,
        high_watermark=9,
        first_batch=[first],
        export_id=str(uuid.uuid4()),
        auth=None,
        request_metadata={},
        scope_metadata={},
    )
    chunks = list(stream)
    assert chunks and all(0 < len(chunk) <= budget for chunk in chunks)
    # Compare complete CSV bytes, including escaped commas/newlines/quotes.
    from app.services.inventory_export import INVENTORY_EXPORT_COLUMNS

    columns = INVENTORY_EXPORT_COLUMNS["endpoints"]
    expected = _csv_record_bytes(columns)
    for row in [first, second]:
        record = _inventory_export_record("endpoints", row)
        expected += _csv_record_bytes([record.get(column) for column in columns])
    assert b"".join(chunks) == expected and calls == [9, 7]
    assert [row["action"] for row in audits] == ["PROJECT_INVENTORY_CSV_EXPORT_COMPLETED"]
    assert audits[0]["metadata"]["result_count"] == 2 and audits[0]["metadata"]["batch_count"] == 2
