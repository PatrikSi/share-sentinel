import importlib.util
import os
import uuid
from pathlib import Path

import pytest
from app.models import (
    Base,
    CollectionSource,
    ComparisonItemChange,
    ComparisonResourceChange,
    Finding,
    FindingOccurrence,
    Item,
    PermissionAssessment,
    PermissionEntry,
    Resource,
    RunComparison,
    ScanRun,
)


@pytest.fixture(scope="module")
def migration_module():
    migration_path = (
        Path(__file__).parents[1]
        / "alembic"
        / "versions"
        / "0020_run_retention_indexes.py"
    )
    spec = importlib.util.spec_from_file_location("run_retention_indexes", migration_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("validity", "expected"),
    [
        (True, []),
        (None, ["CREATE INDEX CONCURRENTLY target"]),
        (
            False,
            [
                "DROP INDEX CONCURRENTLY IF EXISTS target_index",
                "CREATE INDEX CONCURRENTLY target",
            ],
        ),
    ],
)
def test_retention_index_build_recovers_interrupted_concurrent_build(
    monkeypatch,
    migration_module,
    validity: bool | None,
    expected: list[str],
) -> None:
    executed: list[str] = []
    monkeypatch.setattr(migration_module, "_index_validity", lambda _name: validity)
    monkeypatch.setattr(migration_module.op, "execute", executed.append)

    migration_module._ensure_valid_index(
        "target_index",
        "CREATE INDEX CONCURRENTLY target",
    )

    assert executed == expected


def test_retention_indexes_cover_pointer_rechecks_and_foreign_key_deletes(migration_module) -> None:
    statements = dict(migration_module.INDEXES)
    expected_models = {
        "ix_scan_runs_artifact_key_not_null": ScanRun,
        "ix_run_comparisons_baseline_run_id": RunComparison,
        "ix_run_comparisons_current_run_id": RunComparison,
        "ix_findings_latest_run_id_not_null": Finding,
        "ix_findings_latest_comparison_id_not_null": Finding,
        "ix_finding_occurrences_run_id_not_null": FindingOccurrence,
        "ix_finding_occurrences_comparison_id_not_null": FindingOccurrence,
        "ix_collection_sources_last_run_id_not_null": CollectionSource,
        "ix_collection_sources_last_comparison_id_not_null": CollectionSource,
        "ix_resources_endpoint_id": Resource,
        "ix_items_resource_id": Item,
        "ix_permission_assessments_resource_id": PermissionAssessment,
        "ix_permission_assessments_item_id_not_null": PermissionAssessment,
        "ix_permission_entries_principal_id_not_null": PermissionEntry,
        "ix_comparison_changes_before_resource_id": ComparisonResourceChange,
        "ix_comparison_changes_after_resource_id": ComparisonResourceChange,
        "ix_comparison_item_changes_resource_change_id": ComparisonItemChange,
        "ix_comparison_item_changes_before_item_id": ComparisonItemChange,
        "ix_comparison_item_changes_after_item_id": ComparisonItemChange,
    }

    assert set(statements) == set(expected_models)
    for index_name, model in expected_models.items():
        assert "CREATE INDEX CONCURRENTLY" in statements[index_name]
        assert index_name in {index.name for index in model.__table__.indexes}

    for index_name in (
        "ix_scan_runs_artifact_key_not_null",
        "ix_findings_latest_run_id_not_null",
        "ix_findings_latest_comparison_id_not_null",
        "ix_finding_occurrences_run_id_not_null",
        "ix_finding_occurrences_comparison_id_not_null",
        "ix_collection_sources_last_run_id_not_null",
        "ix_collection_sources_last_comparison_id_not_null",
        "ix_permission_assessments_item_id_not_null",
        "ix_permission_entries_principal_id_not_null",
        "ix_comparison_changes_before_resource_id",
        "ix_comparison_changes_after_resource_id",
        "ix_comparison_item_changes_before_item_id",
        "ix_comparison_item_changes_after_item_id",
    ):
        assert "WHERE" in statements[index_name]


def test_retention_index_migration_follows_external_identity_revision(migration_module) -> None:
    assert migration_module.down_revision == "0019_external_identities"


def test_every_scan_run_cascade_or_set_null_path_has_a_leading_index() -> None:
    deleted_tables = {"scan_runs"}
    changed = True
    while changed:
        changed = False
        for table in Base.metadata.tables.values():
            for constraint in table.foreign_key_constraints:
                parent = next(iter(constraint.elements)).column.table.name
                if (
                    parent in deleted_tables
                    and str(constraint.ondelete or "").upper() == "CASCADE"
                    and table.name not in deleted_tables
                ):
                    deleted_tables.add(table.name)
                    changed = True

    missing: list[str] = []
    for table in Base.metadata.tables.values():
        for constraint in table.foreign_key_constraints:
            parent = next(iter(constraint.elements)).column.table.name
            if parent not in deleted_tables:
                continue
            columns = tuple(element.parent.name for element in constraint.elements)
            covered = False
            for index in table.indexes:
                index_columns = tuple(column.name for column in index.columns)
                if index_columns[: len(columns)] != columns:
                    continue
                predicate = index.dialect_options["postgresql"].get("where")
                if predicate is None or all(
                    f"{column} IS NOT NULL" in str(predicate)
                    for column in columns
                ):
                    covered = True
                    break
            if not covered:
                for table_constraint in table.constraints:
                    if table_constraint.__class__.__name__ not in {
                        "PrimaryKeyConstraint",
                        "UniqueConstraint",
                    }:
                        continue
                    constraint_columns = tuple(column.name for column in table_constraint.columns)
                    if constraint_columns[: len(columns)] == columns:
                        covered = True
                        break
            if not covered:
                missing.append(f"{table.name}({','.join(columns)}) -> {parent}")

    assert missing == []


@pytest.mark.skipif(
    not os.getenv("RUN_RETENTION_TEST_DATABASE_URL"),
    reason="set RUN_RETENTION_TEST_DATABASE_URL to exercise PostgreSQL concurrent indexes",
)
def test_postgresql_retention_indexes_build_concurrently_and_are_valid(migration_module) -> None:
    import psycopg

    database_url = os.environ["RUN_RETENTION_TEST_DATABASE_URL"].replace(
        "postgresql+psycopg://",
        "postgresql://",
        1,
    )
    schema = f"run_retention_index_test_{uuid.uuid4().hex}"
    connection = psycopg.connect(database_url, autocommit=True)
    try:
        connection.execute(f'CREATE SCHEMA "{schema}"')
        connection.execute(f'SET search_path TO "{schema}"')
        connection.execute("CREATE TABLE scan_runs (artifact_key varchar(512))")
        connection.execute(
            "CREATE TABLE run_comparisons (baseline_run_id uuid NOT NULL, current_run_id uuid NOT NULL)"
        )
        connection.execute("CREATE TABLE findings (latest_run_id uuid, latest_comparison_id uuid)")
        connection.execute("CREATE TABLE finding_occurrences (run_id uuid, comparison_id uuid)")
        connection.execute(
            "CREATE TABLE collection_sources (last_run_id uuid, last_comparison_id uuid)"
        )
        connection.execute("CREATE TABLE endpoints (id bigint PRIMARY KEY)")
        connection.execute(
            "CREATE TABLE resources (id bigint PRIMARY KEY, endpoint_id bigint NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE items (id bigint PRIMARY KEY, resource_id bigint NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE permission_assessments "
            "(id bigint PRIMARY KEY, resource_id bigint NOT NULL, item_id bigint)"
        )
        connection.execute(
            "CREATE TABLE permission_entries (id bigint PRIMARY KEY, principal_id bigint)"
        )
        connection.execute(
            "CREATE TABLE comparison_resource_changes "
            "(id bigint PRIMARY KEY, before_resource_id bigint, after_resource_id bigint)"
        )
        connection.execute(
            "CREATE TABLE comparison_item_changes "
            "(id bigint PRIMARY KEY, resource_change_id bigint NOT NULL, "
            "before_item_id bigint, after_item_id bigint)"
        )

        for _name, statement in migration_module.INDEXES:
            connection.execute(statement)

        validity_rows = connection.execute(
            """
            SELECT index_class.relname, index_state.indisvalid
            FROM pg_catalog.pg_index AS index_state
            JOIN pg_catalog.pg_class AS index_class
              ON index_class.oid = index_state.indexrelid
            JOIN pg_catalog.pg_namespace AS namespace
              ON namespace.oid = index_class.relnamespace
            WHERE namespace.nspname = %s
              AND index_class.relname = ANY(%s)
            """,
            (schema, [name for name, _statement in migration_module.INDEXES]),
        ).fetchall()
        validity = {str(name): bool(is_valid) for name, is_valid in validity_rows}
        assert validity == {name: True for name, _statement in migration_module.INDEXES}
    finally:
        try:
            connection.execute("SET search_path TO public")
            connection.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        finally:
            connection.close()
