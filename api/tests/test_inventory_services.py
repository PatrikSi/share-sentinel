"""Inventory component ownership and independent explicit runtime adapters."""

import ast
import inspect
import uuid
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.deps import AuthContext
from app.enums import ProjectRole
from app.services import inventory_export, inventory_listing, inventory_queries, inventory_saved_views
from app.services.inventory_listing import InventoryAggregateLimits, InventoryListingRuntime, InventoryListingService
from app.services.inventory_saved_views import SavedInvestigationService, SavedViewRuntime
from fastapi.params import Depends, Param
from sqlalchemy.dialects import postgresql
from starlette.requests import Request


@pytest.mark.parametrize("module", [inventory_export, inventory_listing, inventory_queries, inventory_saved_views])
def test_inventory_domain_services_never_import_router_or_hydrate_module_globals(module):
    source = ast.parse(Path(module.__file__).read_text())
    for node in ast.walk(source):
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("app.routers")
        elif isinstance(node, ast.Import):
            assert all(not alias.name.startswith("app.routers") for alias in node.names)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in {"globals", "exec", "eval", "__import__"}


@pytest.mark.parametrize(
    ("owner", "methods"),
    [
        (SavedInvestigationService, ["list", "create", "update", "delete"]),
        (InventoryListingService, ["stats", "extensions", "items", "resources", "endpoints"]),
        (inventory_export.InventoryExportService, ["response", "batch", "load_batch", "stream", "record_terminal"]),
    ],
)
def test_service_call_contracts_have_no_fastapi_transport_defaults(owner, methods):
    for method in methods:
        parameters = inspect.signature(getattr(owner, method)).parameters.values()
        assert all(not isinstance(parameter.default, (Depends, Param)) for parameter in parameters)


def test_saved_view_runtime_instances_do_not_share_settings_authorization_or_audit_callbacks():
    calls = []
    auth = AuthContext(user_id=uuid.uuid4(), token_id=None, token_project_id=None, token_role=None, token_scopes=None)
    project = uuid.uuid4()
    request = Request({"type": "http", "method": "GET", "path": "/synthetic", "headers": []})

    def service(label, maximum):
        runtime = SavedViewRuntime(
            get_settings=lambda: SimpleNamespace(api_saved_investigations_max_per_project=maximum),
            require_project_role=lambda *args: calls.append((label, "role", args[2].user_id)) or ProjectRole.VIEWER,
            lock_project_mutation_actor=lambda identity, *_args: identity,
            advisory_xact_lock=lambda *_args: None,
            write_audit_event=lambda *_args, **_kwargs: None,
            request_meta=lambda _request: {},
            audit_read=lambda *_args, **kwargs: calls.append((label, "audit", kwargs["action"])),
        )
        return SavedInvestigationService(runtime)

    a, b = service("A", 3), service("B", 7)
    db = SimpleNamespace(execute=lambda _statement: SimpleNamespace(all=lambda: []), commit=lambda: None)
    assert a.list(project, request, db, auth)["max_items"] == 3
    assert b.list(project, request, db, auth)["max_items"] == 7
    assert a.list(project, request, db, auth)["max_items"] == 3
    assert [row[0] for row in calls if row[1] == "role"] == ["A", "B", "A"]
    assert [row[0] for row in calls if row[1] == "audit"] == ["A", "B", "A"]
    with pytest.raises(FrozenInstanceError):
        a.runtime.get_settings = b.runtime.get_settings


def test_listing_limits_are_scoped_to_each_service_without_global_changes():
    limits = InventoryAggregateLimits(fallback_max_items=3)
    runtime = InventoryListingRuntime(
        get_settings=lambda: None,
        require_project_role=lambda *_args: ProjectRole.VIEWER,
        audit_read=lambda *_args, **_kwargs: None,
        limits=limits,
    )
    a = InventoryListingService(runtime)
    b = InventoryListingService(replace(runtime, limits=replace(limits, fallback_max_items=17)))
    run = uuid.uuid4()
    for owner, expected in [(a, 4), (b, 18), (a, 4)]:
        query = owner._bounded_fallback_items([run], name="synthetic_bounded_items")
        sql = str(query.element.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        assert f"LIMIT {expected}" in sql
    assert inventory_listing.INVENTORY_AGGREGATE_FALLBACK_MAX_ITEMS == 100_000


def test_export_batch_runtime_is_independent_and_uses_explicit_tab_queries():
    # No router, global SessionLocal, Redis client or shared service state is
    # needed to construct and execute each domain batch selection.
    queries = []
    db = SimpleNamespace(execute=lambda statement: queries.append(statement) or SimpleNamespace(all=lambda: []))
    runtime = SimpleNamespace(batch_size=3)
    a = inventory_export.InventoryExportService(runtime)
    b = inventory_export.InventoryExportService(SimpleNamespace(batch_size=7))
    for owner, tab, expected in [(a, "items", 3), (b, "resources", 7), (a, "endpoints", 3)]:
        assert owner.batch(db, uuid.uuid4(), tab, [], [], include_deleted=False, high_watermark=99, after_id=90) == []
        sql = str(queries[-1].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        assert f"LIMIT {expected}" in sql
        assert "<= 99" in sql and "< 90" in sql
