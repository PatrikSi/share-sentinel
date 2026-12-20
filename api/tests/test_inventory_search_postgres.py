"""Native search equivalence/cursor/isolation and run-list query amplification."""

import importlib.util
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from app.config import Settings
from app.db import Base, escape_like, get_db
from app.enums import ProjectRole, RunStatus
from app.error_handlers import register_error_handlers
from app.models import Endpoint, Item, Project, ProjectMember, Resource, ScanRun, User
from app.pagination import encode_keyset_cursor
from app.routers import inventory, runs
from app.security import make_access_token
from app.services.inventory_search import paginated_item_search
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, event, or_, select, text
from sqlalchemy.orm import sessionmaker


@pytest.fixture(scope="module")
def pg_engine():
    url = os.getenv("PERFORMANCE_CONTRACT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("PERFORMANCE_CONTRACT_TEST_DATABASE_URL is not configured")
    schema = "search_contract_" + uuid.uuid4().hex
    admin = create_engine(url)
    with admin.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(
        url,
        connect_args={"options": f"-csearch_path={schema},public"},
        execution_options={"schema_translate_map": {None: schema}},
    )
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture
def data(pg_engine):
    factory = sessionmaker(bind=pg_engine, expire_on_commit=False)
    with factory.begin() as db:
        project, outsider = Project(name=uuid.uuid4().hex), Project(name=uuid.uuid4().hex)
        user = User(email=uuid.uuid4().hex + "@example.com", password_hash="unused", is_active=True, is_approved=True)
        db.add_all([project, outsider, user])
        db.flush()
        db.add(ProjectMember(project_id=project.id, user_id=user.id, role=ProjectRole.VIEWER))
        current = ScanRun(
            project_id=project.id,
            name="Synthetic latest collection",
            status=RunStatus.COMPLETE,
            created_at=datetime.now(tz=UTC),
            summary={"items": 100, "errors": 0},
            ingest_progress={},
            collection_context={},
        )
        hidden = ScanRun(project_id=outsider.id, name="Synthetic other project", status=RunStatus.COMPLETE)
        db.add_all([current, hidden])
        db.flush()
        endpoints = []
        resources = []
        for index in range(5):
            endpoint = Endpoint(
                run_id=current.id,
                endpoint_key=f"endpoint-key-{index}",
                hostname=f"hostname-{index}",
                ip=f"192.0.2.{index + 1}",
                provider_metadata={"display_name": f"display-name-{index}", "site_name": f"site-name-{index}"},
            )
            db.add(endpoint)
            db.flush()
            endpoints.append(endpoint)
            resource = Resource(
                run_id=current.id,
                endpoint_id=endpoint.id,
                resource_type="smb_share",
                name=f"resource-name-{index}",
                access_level="readable",
                provider_resource_id=f"resource-id-{index}",
                web_url=f"https://example.test/resource-url-{index}",
            )
            db.add(resource)
            db.flush()
            resources.append(resource)
        ids = []
        for index in range(100):
            item = Item(
                run_id=current.id,
                resource_id=resources[index % 5].id,
                name=f"{'needle-' if index % 3 == 0 else ''}item-name-{index}.{'csv' if index % 2 else 'txt'}",
                path=f"/synthetic/{'needle/' if index % 3 == 0 else ''}item-path-{index}",
                is_dir=index % 11 == 0,
                deleted=index % 17 == 0,
                provider_item_id=f"provider-item-{index}",
                provider_parent_id=f"provider-parent-{index % 7}",
                web_url=f"https://example.test/item-url-{index}",
            )
            db.add(item)
            db.flush()
            ids.append(item.id)
        special = Item(
            run_id=current.id,
            resource_id=resources[0].id,
            name="literal%_\\file.txt",
            path="/synthetic/literal%_\\file",
            is_dir=False,
        )
        db.add(special)
        db.flush()
        ids.append(special.id)
    app = FastAPI()
    app.include_router(inventory.router)
    app.include_router(runs.router)
    register_error_handlers(app)

    def database():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = database
    headers = {"Authorization": "Bearer " + make_access_token(str(user.id), session_version=1)}
    try:
        with TestClient(app) as client:
            yield SimpleNamespace(
                engine=pg_engine,
                factory=factory,
                project=project,
                outsider=outsider,
                user=user,
                run=current,
                resources=resources,
                endpoints=endpoints,
                ids=ids,
                client=client,
                headers=headers,
            )
    finally:
        with factory.begin() as db:
            db.execute(delete(Project).where(Project.id.in_([project.id, outsider.id])))
            db.execute(delete(User).where(User.id == user.id))


def base_statement(project_id):
    return (
        select(Item.id)
        .select_from(Item)
        .join(Resource, (Resource.id == Item.resource_id) & (Resource.run_id == Item.run_id))
        .join(Endpoint, (Endpoint.id == Resource.endpoint_id) & (Endpoint.run_id == Resource.run_id))
        .join(ScanRun, ScanRun.id == Item.run_id)
        .where(ScanRun.project_id == project_id, ScanRun.status.in_([RunStatus.COMPLETE, RunStatus.INGESTING]))
    )


def original_search(pattern):
    # Independent pre-optimization contract: do not derive expected matches from
    # the new grouped predicates or its provider-text index expression.
    return or_(
        Item.name.ilike(pattern, escape="\\"),
        Item.path.ilike(pattern, escape="\\"),
        Item.provider_item_id.ilike(pattern, escape="\\"),
        Item.provider_parent_id.ilike(pattern, escape="\\"),
        Item.web_url.ilike(pattern, escape="\\"),
        Resource.name.ilike(pattern, escape="\\"),
        Resource.provider_resource_id.ilike(pattern, escape="\\"),
        Resource.web_url.ilike(pattern, escape="\\"),
        Endpoint.endpoint_key.ilike(pattern, escape="\\"),
        Endpoint.hostname.ilike(pattern, escape="\\"),
        Endpoint.ip.ilike(pattern, escape="\\"),
        Endpoint.provider_metadata["display_name"].astext.ilike(pattern, escape="\\"),
        Endpoint.provider_metadata["site_name"].astext.ilike(pattern, escape="\\"),
    )


@pytest.mark.parametrize(
    "term",
    [
        "needle",
        "item-name-99",
        "item-path-98",
        "provider-item-97",
        "provider-parent-3",
        "item-url-96",
        "resource-name-2",
        "resource-id-3",
        "resource-url-4",
        "endpoint-key-1",
        "hostname-2",
        "192.0.2.4",
        "display-name-0",
        "site-name-4",
        "literal%_\\",
        "missing-value",
        "   ",
    ],
)
@pytest.mark.parametrize("filtered", [False, True])
def test_search_union_pages_match_full_scope_or_for_all_fields_filters_and_literal_wildcards(data, term, filtered):
    pattern = f"%{escape_like(term.strip())}%"
    statement = base_statement(data.project.id).where(Item.deleted.is_(False))
    if filtered:
        # Filters must constrain each branch before its TopN or later matches disappear.
        statement = statement.where(
            Item.is_dir.is_(False), Item.name.ilike("%.csv"), Resource.id != data.resources[0].id
        )
    with data.factory() as db:
        expected = list(db.execute(statement.where(original_search(pattern)).order_by(Item.id.desc())).scalars())
        observed = []
        cursor = None
        while True:
            query = paginated_item_search(
                statement, pattern=pattern, cursor=cursor, limit=7, columns=inventory.INVENTORY_ITEM_CURSOR
            )
            rows = list(db.execute(query).scalars())
            observed.extend(rows[:7])
            if len(rows) <= 7:
                break
            cursor = encode_keyset_cursor(SimpleNamespace(id=rows[6]), inventory.INVENTORY_ITEM_CURSOR)
        assert observed == expected and len(observed) == len(set(observed))
        assert all(value in data.ids for value in observed)


def test_provider_index_refinement_rejects_cross_field_only_matches(data):
    with data.factory.begin() as db:
        item = db.get(Item, data.ids[1])
        item.provider_item_id, item.provider_parent_id, item.web_url = "uniquealpha", "uniquebeta", None
    statement = base_statement(data.project.id)
    with data.factory() as db:
        for term, expected in (
            ("uniquealpha uniquebeta", []),
            ("uniquealpha", [data.ids[1]]),
            ("uniquebeta", [data.ids[1]]),
        ):
            query = paginated_item_search(
                statement,
                pattern=f"%{escape_like(term)}%",
                cursor=None,
                limit=7,
                columns=inventory.INVENTORY_ITEM_CURSOR,
            )
            assert list(db.execute(query).scalars()) == expected


@pytest.mark.parametrize("wrong_definition", ["name", "empty_separator", "two_space_separator"])
def test_concurrent_index_migration_is_repeatable_reversible_and_rejects_wrong_definition(pg_engine, wrong_definition):
    path = Path(__file__).parents[1] / "alembic/versions/0025_inventory_search_index.py"
    spec = importlib.util.spec_from_file_location("inventory_index_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with pg_engine.connect() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            assert migration.index_state(connection) is None
            connection.commit()
            migration.upgrade()
            assert migration.index_state(connection).indisvalid
            connection.commit()
            migration.upgrade()
            assert migration.index_state(connection).indisvalid
            connection.commit()
            migration.downgrade()
            if wrong_definition == "name":
                definition = "name"
                predicate = ""
            else:
                replacement = " || '' || " if wrong_definition == "empty_separator" else " || '  ' || "
                definition = "(" + migration.EXPRESSION.replace(" || ' ' || ", replacement) + ")"
                predicate = " WHERE " + migration.PREDICATE
            connection.execute(
                text(f"CREATE INDEX {migration.INDEX_NAME} ON items USING gin({definition} gin_trgm_ops){predicate}")
            )
            connection.commit()
            with pytest.raises(RuntimeError, match="unexpected definition"):
                migration.upgrade()
            connection.rollback()
            migration.downgrade()
            migration.upgrade()
            assert migration.index_state(connection).indisvalid


@pytest.mark.parametrize("branches", [True, False])
def test_asgi_search_cursor_is_project_scoped_and_other_query_filters_still_apply(data, monkeypatch, branches):
    settings = Settings(_env_file=None, api_inventory_search_branches=branches)
    monkeypatch.setattr(inventory, "get_settings", lambda: settings)
    url = f"/projects/{data.project.id}/inventory/items"
    response = data.client.get(
        url, params={"q": "needle", "limit": 5, "ext": "csv", "is_dir": "false"}, headers=data.headers
    )
    assert response.status_code == 200, response.text
    first = response.json()
    assert len(first["items"]) == 5 and first["next_cursor"]
    assert all(row["name"].endswith(".csv") and not row["is_dir"] for row in first["items"])
    second = data.client.get(
        url,
        params={"q": "needle", "limit": 5, "ext": "csv", "is_dir": "false", "cursor": first["next_cursor"]},
        headers=data.headers,
    )
    assert second.status_code == 200
    assert not {row["id"] for row in first["items"]} & {row["id"] for row in second.json()["items"]}
    denied = data.client.get(
        f"/projects/{data.outsider.id}/inventory/items",
        params={"q": "needle", "cursor": first["next_cursor"]},
        headers=data.headers,
    )
    assert denied.status_code == 403


def test_run_list_query_count_does_not_grow_per_returned_run_after_read_audit_commit(data):
    with data.factory.begin() as db:
        for index in range(50):
            db.add(
                ScanRun(
                    project_id=data.project.id,
                    name=f"Synthetic history {index}",
                    status=RunStatus.COMPLETE,
                    created_at=datetime.now(tz=UTC) - timedelta(days=index + 1),
                    summary={"items": index, "errors": 0},
                    ingest_progress={},
                    collection_context={},
                )
            )
    statements = []
    # Production sessions expire ORM rows on commit. This regression must do
    # the same or serialization after the audit commit cannot reveal the N+1.
    data.factory.configure(expire_on_commit=True)

    def record(*args):
        statements.append(args[2])

    event.listen(data.engine, "before_cursor_execute", record)
    try:
        response = data.client.get(f"/projects/{data.project.id}/runs", params={"limit": 5}, headers=data.headers)
        assert response.status_code == 200, response.text
        small = len(statements)
        statements.clear()
        response = data.client.get(f"/projects/{data.project.id}/runs", params={"limit": 50}, headers=data.headers)
        assert response.status_code == 200, response.text
        large = len(statements)
        assert len(response.json()["items"]) == 50
        assert large <= small + 2, (small, large)
        assert response.json()["items"][0]["summary"]["items"] == 100
        assert response.json()["items"][0]["summary"]["actionable_issues"] == 0
    finally:
        event.remove(data.engine, "before_cursor_execute", record)
        data.factory.configure(expire_on_commit=False)
