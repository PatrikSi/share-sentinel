"""Synthetic, explicitly configured ASGI/PostgreSQL/Redis security fixtures.

No application .env, production records, external IdP or outbound recipient is
used. Each test owns a random schema/project namespace and at most four clients.
"""

import importlib
import importlib.util
import os
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import redis
from app import deps as deps_module
from app.db import Base, get_db
from app.deps import AuthContext
from app.enums import AccessLevel, ProjectRole, ResourceType, RunStatus
from app.error_handlers import register_error_handlers
from app.middleware import RequestContextMiddleware
from app.models import (
    ApiToken,
    CollectionSource,
    Endpoint,
    Finding,
    FindingOccurrence,
    Project,
    ProjectMember,
    RefreshToken,
    Resource,
    RunComparison,
    ScanRun,
    User,
)
from app.routers import (
    auth,
    comparisons,
    inventory,
    monitoring,
    notifications,
    policy_configuration,
    projects,
    reports,
    runs,
    settings,
    source_history,
    users,
)
from app.security import hash_external_token, make_access_token
from app.services import evidence_reports
from app.token_scopes import default_scopes_for_project_role
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, select, text
from sqlalchemy.orm import sessionmaker


@pytest.fixture(scope="module")
def security_engine():
    url = os.getenv("SECURITY_TEST_DATABASE_URL")
    if not url:
        pytest.skip("SECURITY_TEST_DATABASE_URL must identify a disposable test database")
    # Focused worker/API contract runs must include installed feature metadata
    # even before the application's registry import is integrated. The B-only
    # baseline remains runnable without the separate identity feature module.
    if importlib.util.find_spec("app.identity_models") is not None:
        importlib.import_module("app.identity_models")
    schema = f"security_contract_{uuid.uuid4().hex}"
    admin = create_engine(url)
    with admin.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(url, connect_args={"options": f"-csearch_path={schema},public -cstatement_timeout=5000 -clock_timeout=4000"},
        execution_options={"schema_translate_map": {None: schema}})
    try:
        Base.metadata.create_all(engine)
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture
def security_redis(monkeypatch):
    url = os.getenv("SECURITY_TEST_REDIS_URL")
    if not url:
        pytest.skip("SECURITY_TEST_REDIS_URL must identify a dedicated disposable Redis instance/database")
    client = redis.Redis.from_url(url, decode_responses=True, socket_timeout=2, socket_connect_timeout=2)
    assert client.ping()
    # Real Redis clients, not fail-open stubs. Do not FLUSHDB: unrelated tests
    # sharing a CI instance keep their keys. Test identities/namespaces are new.
    for limiter in [auth.rate_limiter, inventory.rate_limiter, reports.rate_limiter, notifications.rate_limiter]:
        monkeypatch.setattr(limiter, "_redis", client)
    monkeypatch.setattr(auth, "oidc_redis_client", client)
    monkeypatch.setattr(inventory.inventory_export_admission, "_redis", client)
    monkeypatch.setattr(reports.report_admission, "_redis", client)
    yield client
    client.close()


@pytest.fixture
def security_data(security_engine, monkeypatch):
    factory = sessionmaker(bind=security_engine, autoflush=False, expire_on_commit=False)
    for module in [inventory, runs, evidence_reports, settings]:
        monkeypatch.setattr(module, "SessionLocal", factory)

    def persist_usage(token_id, now):
        with factory.begin() as db:
            token = db.get(ApiToken, token_id)
            if token is not None:
                token.last_used_at = now

    monkeypatch.setattr(deps_module, "_persist_api_token_last_used", persist_usage)
    prefix = f"security-{uuid.uuid4().hex}"
    now = datetime.now(tz=UTC)
    with factory.begin() as db:
        actor = User(email=f"{prefix}-actor@example.com", password_hash="unused")
        target = User(email=f"{prefix}-target@example.com", password_hash="unused")
        keeper = User(email=f"{prefix}-keeper@example.com", password_hash="unused", is_sysadmin=True)
        db.add_all([actor, target, keeper])
        a = Project(name=prefix + "-A")
        b = Project(name=prefix + "-B")
        db.add_all([a, b])
        db.flush()
        db.add_all([ProjectMember(project_id=a.id, user_id=actor.id, role=ProjectRole.ADMIN),
            ProjectMember(project_id=b.id, user_id=actor.id, role=ProjectRole.VIEWER),
            ProjectMember(project_id=a.id, user_id=target.id, role=ProjectRole.VIEWER),
            ProjectMember(project_id=a.id, user_id=keeper.id, role=ProjectRole.ADMIN)])
        fixtures = []
        for project, label in [(a, "ADMITTED"), (b, "FOREIGN_PRIVATE")]:
            source = CollectionSource(project_id=project.id, source_key=uuid.uuid4().hex,
                provider="smb", display_name=f"{label} source", assessed_identity="SYNTHETIC\\reader")
            db.add(source)
            db.flush()
            baseline = ScanRun(project_id=project.id, source_id=source.id, name=label + " baseline", status=RunStatus.COMPLETE,
                created_at=now - timedelta(minutes=1))
            run = ScanRun(project_id=project.id, source_id=source.id, name=label + " run", status=RunStatus.COMPLETE,
                summary={"resources": 1, "items": 0, "endpoints": 1, "errors": 0})
            db.add_all([baseline, run])
            db.flush()
            endpoint = Endpoint(run_id=run.id, endpoint_key=f"{label}:445", provider="smb", hostname=label)
            db.add(endpoint)
            db.flush()
            resource = Resource(run_id=run.id, endpoint_id=endpoint.id, resource_type=ResourceType.SMB_SHARE,
                provider="smb", name=f"{label} resource", identity_key="a" * 64, access_level=AccessLevel.READABLE)
            db.add(resource)
            comparison = RunComparison(project_id=project.id, source_id=source.id, baseline_run_id=baseline.id,
                current_run_id=run.id, state="complete", algorithm_version="resource-evidence-v3", options_hash="a" * 64)
            db.add(comparison)
            db.flush()
            finding = Finding(project_id=project.id, source_id=source.id, policy_id="smb.write_observed", policy_version=1,
                title=f"{label} finding", description=f"{label} evidence", severity="high", dedupe_key="a" * 64,
                latest_run_id=run.id, latest_comparison_id=comparison.id,
                evidence={"state": "bounded", "summary": {"observed": label}, "refs": {"run_id": str(run.id)}})
            db.add(finding)
            db.flush()
            db.add(FindingOccurrence(finding_id=finding.id, run_id=run.id, comparison_id=comparison.id,
                occurrence_key="a" * 64, policy_id=finding.policy_id, policy_version=1, evidence_state="bounded", evidence=finding.evidence))
            fixtures.append(SimpleNamespace(project=project.id, source=source.id, run=run.id, resource=resource.id,
                finding=finding.id, comparison=comparison.id))
        session_raw = "synthetic-session-" + uuid.uuid4().hex
        refresh = RefreshToken(user_id=actor.id, token_hash=hash_external_token(session_raw), expires_at=now + timedelta(hours=1))
        db.add(refresh)
        db.flush()

    app = FastAPI()
    register_error_handlers(app)
    app.add_middleware(RequestContextMiddleware)
    for module in [auth, projects, users, monitoring, runs, inventory, comparisons, reports, source_history, notifications, policy_configuration, settings]:
        app.include_router(module.router)

    def database():
        with factory() as db:
            try:
                yield db
            except Exception:
                db.rollback()
                raise

    app.dependency_overrides[get_db] = database
    request_count = [0]

    @app.middleware("http")
    async def enforce_test_budget(request, call_next):
        request_count[0] += 1
        assert request_count[0] <= 100, "bounded per-case request budget exceeded"
        return await call_next(request)

    @contextmanager
    def client():
        # Distinct synthetic callers keep real rate buckets isolated across
        # cases; concurrent clients in one case still share the same address.
        suffix = prefix[-6:]
        client_ip = "127." + ".".join(str(int(suffix[index:index + 2], 16)) for index in (0, 2, 4))
        with TestClient(app, raise_server_exceptions=False, client=(client_ip, 41000)) as api:
            yield api

    data = SimpleNamespace(prefix=prefix, engine=security_engine, factory=factory, actor=actor.id, target=target.id,
        keeper=keeper.id, refresh=refresh.id, refresh_raw=session_raw, a=fixtures[0], b=fixtures[1], app=app, client=client,
        now=now, request_count=request_count,
        auth=AuthContext(user_id=actor.id, token_id=None, token_project_id=None, token_role=None, token_scopes=None,
            session_version=1, session_id=refresh.id))
    data.credential = lambda actor, **kwargs: credential(data, actor, **kwargs)
    data.domain_state = lambda: domain_state(data)
    yield data
    with factory.begin() as db:
        db.execute(delete(Project).where(Project.name.like(prefix + "%")))
        db.execute(delete(User).where(User.email.like(prefix + "%")))


def credential(data, actor: str, *, scopes: list[str] | None = None):
    """Set one synthetic principal's state; return a real session/token credential."""
    if actor == "anonymous":
        return {}
    role = ProjectRole.VIEWER if actor in {"viewer", "reader-token"} else (
        ProjectRole.OPERATOR if actor in {"operator", "operator-token"} else ProjectRole.ADMIN)
    with data.factory.begin() as db:
        user = db.get(User, data.actor)
        user.is_active = not actor.startswith("disabled")
        user.is_approved = not actor.startswith("unapproved")
        user.is_sysadmin = actor == "sysadmin"
        user.session_version = 2 if actor == "stale-session" else 1
        membership = db.get(ProjectMember, {"project_id": data.a.project, "user_id": data.actor})
        if actor in {"outsider", "sysadmin"}:
            db.delete(membership)
        else:
            membership.role = role
        if actor in {"revoked-session", "expired-session"}:
            refresh = db.get(RefreshToken, data.refresh)
            if actor == "revoked-session":
                refresh.revoked_at = data.now
            else:
                refresh.expires_at = data.now - timedelta(seconds=1)
        if actor.endswith("token"):
            raw = "synthetic-token-" + uuid.uuid4().hex
            db.add(ApiToken(project_id=data.a.project, user_id=data.actor, token_hash=hash_external_token(raw),
                name="Synthetic credential", role=role, scopes=scopes or (["read:projects"] if actor == "wrong-scope-token" else default_scopes_for_project_role(role)),
                revoked_at=data.now if actor == "revoked-token" else None,
                expires_at=data.now - timedelta(seconds=1) if actor == "expired-token" else data.now + timedelta(hours=1)))
        else:
            raw = make_access_token(str(data.actor), 1, str(data.refresh))
    return {"Authorization": "Bearer " + raw}


def domain_state(data):
    """Exclude legitimate credential last-use bookkeeping and failure audit logs."""
    with data.factory() as db:
        return {
            "sources": db.execute(select(CollectionSource.id, CollectionSource.display_name, CollectionSource.enabled,
                CollectionSource.expected_interval_seconds).order_by(CollectionSource.id)).all(),
            "findings": db.execute(select(Finding.id, Finding.status, Finding.revision, Finding.assignee_user_id).order_by(Finding.id)).all(),
            "members": db.execute(select(ProjectMember.project_id, ProjectMember.user_id, ProjectMember.role)
                .order_by(ProjectMember.project_id, ProjectMember.user_id)).all(),
            "users": db.execute(select(User.id, User.email, User.is_active, User.is_approved, User.is_sysadmin, User.session_version).order_by(User.id)).all(),
            "projects": db.execute(select(Project.id, Project.name).order_by(Project.id)).all(),
        }
