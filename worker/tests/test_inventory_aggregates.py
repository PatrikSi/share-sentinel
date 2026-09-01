import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from worker import main


class _Result:
    def __init__(self, *, row: Any = None, rows: list[tuple[Any, ...]] | None = None):
        self.row = row
        self.rows = rows or []

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.rows


class _AggregateConnection:
    def __init__(self, extension_rows: list[tuple[Any, ...]]):
        self.extension_rows = extension_rows
        self.queries: list[str] = []

    def execute(self, query, _params=None):
        self.queries.append(str(query))
        if "COUNT(DISTINCT" in query:
            return _Result(row=(7, 5, 2, 3))
        if "GROUP BY LOWER" in query:
            return _Result(rows=self.extension_rows)
        raise AssertionError(f"unexpected query: {query}")

    @contextmanager
    def transaction(self):
        yield


def test_inventory_aggregate_matches_active_item_semantics_and_caps_extensions(monkeypatch) -> None:
    monkeypatch.setattr(main, "INVENTORY_AGGREGATE_EXTENSION_LIMIT", 2)
    connection = _AggregateConnection([(".txt", 4), (".pdf", 2), (".docx", 1)])

    aggregate = main.build_run_inventory_aggregate(connection, "11111111-1111-1111-1111-111111111111")

    assert aggregate["items"] == 7
    assert aggregate["files"] == 5
    assert aggregate["directories"] == 2
    assert aggregate["file_types"] == 3
    assert aggregate["extensions"] == [{"ext": ".txt", "count": 4}, {"ext": ".pdf", "count": 2}]
    assert aggregate["extensions_truncated"] is True
    assert aggregate["extensions_materialized"] == 2
    assert all("deleted IS FALSE" in query for query in connection.queries)
    assert all("is_dir IS FALSE" in query for query in connection.queries if "GROUP BY LOWER" in query)


def test_inventory_aggregate_rejects_inconsistent_item_type_totals() -> None:
    connection = _AggregateConnection([])
    original_execute = connection.execute

    def _execute(query, params=None):
        if "COUNT(DISTINCT" in query:
            connection.queries.append(str(query))
            return _Result(row=(8, 5, 2, 3))
        return original_execute(query, params)

    connection.execute = _execute  # type: ignore[method-assign]

    with pytest.raises(RuntimeError, match="item-type counts are inconsistent"):
        main.build_run_inventory_aggregate(connection, "11111111-1111-1111-1111-111111111111")


def test_completion_defers_derived_aggregate_failure_without_failing_valid_ingest(monkeypatch) -> None:
    connection = _AggregateConnection([])
    monkeypatch.setattr(
        main,
        "build_run_inventory_aggregate",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("derived invariant failed")),
    )

    aggregate = main.build_completion_inventory_aggregate(
        connection,
        "11111111-1111-1111-1111-111111111111",
    )

    assert aggregate["state"] == "retrying"
    assert aggregate["attempt_count"] == 0
    assert aggregate["error_code"] == "INVENTORY_AGGREGATE_BUILD_DEFERRED"
    assert "derived invariant failed" not in aggregate.values()


def test_inventory_aggregate_rejects_oversized_extension() -> None:
    connection = _AggregateConnection([("." + "x" * 255, 1)])

    with pytest.raises(RuntimeError, match="outside normalized bounds"):
        main.build_run_inventory_aggregate(connection, "11111111-1111-1111-1111-111111111111")


def test_legacy_discovery_excludes_current_schema_terminal_poison_rows(monkeypatch) -> None:
    captured: dict[str, Any] = {}

    class _DiscoveryConnection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, query, params=None):
            captured["query"] = str(query)
            captured["params"] = params
            return _Result(rows=[])

    monkeypatch.setattr(main, "connect_database", lambda: _DiscoveryConnection())

    assert main.discover_unmaterialized_inventory_aggregates(limit=99) == []
    assert "state}', '') = 'failed'" in captured["query"]
    assert captured["params"] == ("1", "1", 10)
    assert main.inventory_aggregate_repair_retry_scheduled(4) is True
    assert main.inventory_aggregate_repair_retry_scheduled(5) is False


def test_inventory_aggregate_job_identity_is_isolated_from_ingest() -> None:
    run_id = "11111111-1111-1111-1111-111111111111"
    assert main._worker_job_identity({"job_type": "inventory_aggregate", "run_id": run_id}) == (
        "inventory_aggregate",
        run_id,
        run_id,
    )
