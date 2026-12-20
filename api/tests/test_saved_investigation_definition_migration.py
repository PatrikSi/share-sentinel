import importlib.util
import json
import os
import uuid
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.deps import AuthContext
from app.models import SavedInvestigation
from app.routers import inventory as inventory_router
from app.schemas import SavedInvestigationIn, SavedInvestigationUpdateIn
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from starlette.requests import Request


def _migration_module():
    path = (
        Path(__file__).parents[1]
        / "alembic"
        / "versions"
        / "0021_saved_investigation_definition_trust.py"
    )
    spec = importlib.util.spec_from_file_location("saved_view_definition_trust", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_saved_investigation_definition_trust_migration_matches_model_and_chain() -> None:
    migration = _migration_module()

    assert migration.down_revision == "0020_run_retention_indexes"
    assert SavedInvestigation.__table__.c.definition_schema_version.nullable is True
    assert SavedInvestigation.__table__.c.definition_size_bytes.nullable is True
    assert SavedInvestigation.__table__.c.definition_schema_version.type.python_type is int
    assert SavedInvestigation.__table__.c.definition_size_bytes.type.python_type is int


class _FlushOnlySession(Session):
    def commit(self) -> None:
        self.flush()


def _request(path: str, method: str = "GET") -> Request:
    return Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }
    )


@pytest.mark.skipif(
    not os.getenv("SAVED_INVESTIGATION_TEST_DATABASE_URL"),
    reason="set SAVED_INVESTIGATION_TEST_DATABASE_URL to exercise PostgreSQL JSONB admission",
)
def test_postgresql_upgrade_preserves_small_legacy_view_and_quarantines_compressed_bomb(
    monkeypatch,
) -> None:
    engine = create_engine(os.environ["SAVED_INVESTIGATION_TEST_DATABASE_URL"])
    schema = f"saved_view_upgrade_{uuid.uuid4().hex}"
    project_id = uuid.uuid4()
    normal_id = uuid.uuid4()
    bomb_id = uuid.uuid4()
    normal_definition = {
        "active_tab": "items",
        "filters": {"ext_filter": ".xlsx", "include_deleted": False},
        "selected_run_ids": [],
    }
    connection = engine.connect()
    transaction = connection.begin()
    session: Session | None = None
    try:
        connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        connection.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
        connection.execute(
            text(
                """
                CREATE TABLE saved_investigations (
                    id uuid PRIMARY KEY,
                    project_id uuid NOT NULL,
                    created_by_user_id uuid,
                    name varchar(120) NOT NULL,
                    description text,
                    target_tab varchar(32) NOT NULL DEFAULT 'items',
                    query_text text NOT NULL DEFAULT '',
                    definition jsonb NOT NULL DEFAULT '{}'::jsonb,
                    created_at timestamptz NOT NULL DEFAULT now(),
                    updated_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO saved_investigations (
                    id, project_id, name, target_tab, query_text, definition
                ) VALUES (
                    :normal_id, :project_id, 'Ordinary legacy view', 'items', 'ext:.xlsx',
                    CAST(:normal_definition AS jsonb)
                )
                """
            ),
            {
                "normal_id": normal_id,
                "project_id": project_id,
                "normal_definition": json.dumps(normal_definition),
            },
        )
        connection.execute(
            text(
                """
                INSERT INTO saved_investigations (
                    id, project_id, name, target_tab, query_text, definition
                ) VALUES (
                    :bomb_id, :project_id, 'Compressed legacy bomb', 'items', '',
                    jsonb_build_object('value', repeat('x', 4194304))
                )
                """
            ),
            {"bomb_id": bomb_id, "project_id": project_id},
        )

        migration = _migration_module()
        monkeypatch.setattr(
            migration,
            "op",
            Operations(MigrationContext.configure(connection)),
        )
        migration.upgrade()

        storage_rows = connection.execute(
            text(
                """
                SELECT name, pg_column_compression(definition), pg_column_size(definition)
                FROM saved_investigations
                ORDER BY name
                """
            )
        ).all()
        storage = {row[0]: (row[1], int(row[2])) for row in storage_rows}
        assert storage["Ordinary legacy view"][0] is None
        assert storage["Ordinary legacy view"][1] <= (
            inventory_router.SAVED_INVESTIGATION_LEGACY_SAFE_STORAGE_BYTES
        )
        assert storage["Compressed legacy bomb"][0] is not None
        assert storage["Compressed legacy bomb"][1] < 64 * 1024

        monkeypatch.setattr(inventory_router, "require_project_role", lambda *_args, **_kwargs: None)
        # This historical-schema fixture exercises JSONB migration/admission,
        # with identity checks isolated just like the initial route guard.
        # Real identity/role locking is covered by the native security matrix.
        monkeypatch.setattr(inventory_router, "lock_project_mutation_actor", lambda auth, *_args, **_kwargs: auth)
        monkeypatch.setattr(inventory_router, "_audit_read", lambda *_args, **_kwargs: None)
        monkeypatch.setattr(inventory_router, "write_audit_event", lambda *_args, **_kwargs: None)
        monkeypatch.setattr(inventory_router, "advisory_xact_lock", lambda *_args, **_kwargs: None)
        auth = AuthContext(
            user_id=uuid.uuid4(),
            token_id=None,
            token_project_id=None,
            token_role=None,
            token_scopes=None,
        )
        session = _FlushOnlySession(bind=connection)
        listed = inventory_router.list_saved_investigations(
            project_id,
            _request(f"/projects/{project_id}/inventory/investigations"),
            db=session,
            _=auth,
            auth=auth,
        )
        items_by_name = {item["name"]: item for item in listed["items"]}
        assert items_by_name["Ordinary legacy view"]["definition"] == normal_definition
        assert items_by_name["Ordinary legacy view"]["definition_trust_state"] == "legacy_safe"
        assert items_by_name["Compressed legacy bomb"]["definition"] is None
        assert items_by_name["Compressed legacy bomb"]["definition_unavailable_reason"] == (
            "legacy_definition_quarantined"
        )

        promoted = inventory_router.update_saved_investigation(
            project_id,
            normal_id,
            SavedInvestigationUpdateIn(
                expected_updated_at=items_by_name["Ordinary legacy view"]["updated_at"],
                name="Ordinary legacy view promoted",
            ),
            _request(
                f"/projects/{project_id}/inventory/investigations/{normal_id}",
                "PATCH",
            ),
            db=session,
            _user=object(),
            _=auth,
            auth=auth,
        )
        assert promoted["definition"] == normal_definition
        promoted_metadata = connection.execute(
            text(
                """
                SELECT definition_schema_version, definition_size_bytes
                FROM saved_investigations
                WHERE id = :normal_id
                """
            ),
            {"normal_id": normal_id},
        ).one()
        assert promoted_metadata[0] == 1
        assert 0 < int(promoted_metadata[1]) <= 32 * 1024

        created = inventory_router.create_saved_investigation(
            project_id,
            SavedInvestigationIn(
                name="JSONB-stable view",
                definition={"active_tab": "items", "ordinal": 10**18},
            ),
            _request(f"/projects/{project_id}/inventory/investigations", "POST"),
            db=session,
            _user=object(),
            _=auth,
            auth=auth,
        )
        listed_after_create = inventory_router.list_saved_investigations(
            project_id,
            _request(f"/projects/{project_id}/inventory/investigations"),
            db=session,
            _=auth,
            auth=auth,
        )
        created_list_item = next(
            item for item in listed_after_create["items"] if item["id"] == created.id
        )
        assert created_list_item["definition"] == {"active_tab": "items", "ordinal": 10**18}
        assert created_list_item["definition_trust_state"] == "trusted"

        updated = inventory_router.update_saved_investigation(
            project_id,
            created.id,
            SavedInvestigationUpdateIn(
                expected_updated_at=created.updated_at,
                name="JSONB-stable view renamed",
            ),
            _request(
                f"/projects/{project_id}/inventory/investigations/{created.id}",
                "PATCH",
            ),
            db=session,
            _user=object(),
            _=auth,
            auth=auth,
        )
        assert updated["name"] == "JSONB-stable view renamed"
        assert updated["definition"] == {"active_tab": "items", "ordinal": 10**18}
    finally:
        if session is not None:
            session.close()
        if transaction.is_active:
            transaction.rollback()
        connection.close()
        with engine.begin() as cleanup:
            cleanup.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()
