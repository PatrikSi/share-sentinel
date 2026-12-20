"""Native synthetic operator-policy, fencing, history and outbox contracts."""

import os
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.db import Base
from app.maintenance.lifecycle_models import MaintenancePlan, MaintenanceRun, MaintenanceSchedule
from app.maintenance.lifecycle_policy import OperatorPolicy, SchedulePolicy, canonical, fingerprint
from app.maintenance.lifecycle_service import (
    MaintenanceError,
    approve_plan,
    claim_schedule,
    configure,
    evaluate_backup_staleness,
    finish,
    heartbeat,
    prune_run_history,
    recover_abandoned,
    save_plan,
)
from app.models import Project
from app.notification_models import NotificationEvent
from sqlalchemy import create_engine, func, select, text, update
from sqlalchemy.orm import sessionmaker


@pytest.fixture(scope="module")
def pg_engine():
    url = os.getenv("MAINTENANCE_TEST_DATABASE_URL")
    if not url:
        pytest.skip("MAINTENANCE_TEST_DATABASE_URL is not configured")
    schema = "maintenance_" + uuid.uuid4().hex
    admin = create_engine(url)
    with admin.begin() as db:
        db.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        db.execute(text(f'CREATE SCHEMA "{schema}"'))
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
        with admin.begin() as db:
            db.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture
def data(pg_engine):
    factory = sessionmaker(bind=pg_engine, expire_on_commit=False)
    now = datetime.now(UTC)
    with factory.begin() as db:
        project = Project(name="maintenance-" + uuid.uuid4().hex)
        db.add(project)
        db.flush()
    return SimpleNamespace(factory=factory, now=now, project=project)


def policy(data, **changes):
    value = {
        "id": str(uuid.uuid4()),
        "label": "Synthetic plan",
        "operation": "retention_plan",
        "enabled": True,
        "retention": {"all_projects": True},
        "notify_projects": [str(data.project.id)],
    }
    value.update(changes)
    return SchedulePolicy.model_validate_json(canonical(value))


def install(data, value):
    document = OperatorPolicy(schedules=[value])
    with data.factory.begin() as db:
        digest = configure(db, document, None, data.now)["policy_sha256"]
        configure(db, document, digest, data.now)


def test_configure_is_dry_by_default_and_exact_confirmation(data):
    value = policy(data)
    document = OperatorPolicy(schedules=[value])
    with data.factory.begin() as db:
        result = configure(db, document, None, data.now)
        assert not result["applied"]
        assert db.get(MaintenanceSchedule, value.id) is None
        with pytest.raises(MaintenanceError, match="CONFIRMATION_MISMATCH"):
            configure(db, document, "a" * 64, data.now)
    install(data, value)
    with data.factory.begin() as db:
        assert db.get(MaintenanceSchedule, value.id).policy_sha256 == fingerprint(value.public_dict())


def test_missing_notification_project_rejects_policy(data):
    value = policy(data, notify_projects=[str(uuid.uuid4())])
    document = OperatorPolicy(schedules=[value])
    with data.factory.begin() as db:
        digest = configure(db, document, None, data.now)["policy_sha256"]
        with pytest.raises(MaintenanceError, match="PROJECT_UNAVAILABLE"):
            configure(db, document, digest, data.now)


def test_claim_skip_locked_and_running_deduplication(data):
    value = policy(data)
    install(data, value)
    with data.factory.begin() as first, data.factory.begin() as second:
        claim = claim_schedule(first, data.now, value.id)
        assert claim[0].state == "running"
        assert claim_schedule(second, data.now, value.id) is None
    with data.factory.begin() as db:
        assert claim_schedule(db, data.now + timedelta(hours=25), value.id) is None


def test_heartbeat_wrong_owner_expiry_and_policy_revocation(data):
    value = policy(data)
    install(data, value)
    with data.factory.begin() as db:
        run, _, _ = claim_schedule(db, data.now, value.id)
    with data.factory.begin() as db:
        assert not heartbeat(db, run.id, uuid.uuid4(), value, data.now)
        assert heartbeat(db, run.id, run.owner_token, value, data.now + timedelta(seconds=5))
        assert not heartbeat(db, run.id, run.owner_token, value, data.now + timedelta(seconds=40))
    # Complete policy import revokes an in-flight child through revision fencing.
    with data.factory.begin() as db:
        empty = OperatorPolicy(schedules=[])
        digest = configure(db, empty, None, data.now)["policy_sha256"]
        configure(db, empty, digest, data.now)
    with data.factory.begin() as db:
        assert not heartbeat(db, run.id, run.owner_token, value, data.now + timedelta(seconds=10))


def test_approval_scope_expiry_and_single_attempt_consumption(data):
    draft = policy(data, operation="retention_plan")
    with data.factory.begin() as db:
        plan = save_plan(db, draft, {"plan_sha256": "a" * 64}, "a" * 64, data.now)
    with data.factory.begin() as db:
        with pytest.raises(MaintenanceError, match="CONFIRMATION_MISMATCH"):
            approve_plan(db, plan.id, "b" * 64, "operator", data.now)
        approve_plan(db, plan.id, "a" * 64, "operator", data.now)
    value = policy(data, operation="retention_apply", allow_destructive=True, plan_id=str(plan.id))
    install(data, value)
    with data.factory.begin() as db:
        run, _, approved = claim_schedule(db, data.now, value.id)
        assert approved["id"] == str(plan.id)
        assert not db.get(MaintenanceSchedule, value.id).enabled
        assert db.get(MaintenancePlan, plan.id).state == "applied"
    with data.factory.begin() as db:
        assert heartbeat(db, run.id, run.owner_token, value, data.now + timedelta(seconds=2))
        assert finish(
            db,
            run.id,
            run.owner_token,
            value,
            data.now + timedelta(seconds=3),
            state="failed",
            result={"partial_work": True},
            error_code="REVIEW_AUDIT",
        )
    # Re-enabling the old policy never authorizes replay of the consumed set.
    install(data, value)
    with data.factory.begin() as db:
        failed, _, _ = claim_schedule(db, data.now, value.id)
        assert failed.state == "failed" and failed.result["operation_started"] is False


def test_scope_change_and_expired_plan_have_durable_guard_result(data):
    draft = policy(data)
    with data.factory.begin() as db:
        plan = save_plan(db, draft, {}, "c" * 64, data.now)
    with data.factory.begin() as db:
        approve_plan(db, plan.id, "c" * 64, "operator", data.now)
    value = policy(
        data,
        operation="retention_apply",
        allow_destructive=True,
        plan_id=str(plan.id),
        retention={"all_projects": True, "max_delete": 101},
    )
    install(data, value)
    with data.factory.begin() as db:
        run, _, _ = claim_schedule(db, data.now, value.id)
        assert run.error_code == "APPROVED_PLAN_SCOPE_CHANGED"
    with data.factory.begin() as db:
        row = db.get(MaintenancePlan, plan.id)
        row.expires_at = data.now - timedelta(seconds=1)
    with data.factory.begin() as db:
        run, _, _ = claim_schedule(db, data.now, value.id)
        assert run.error_code == "APPROVED_PLAN_REQUIRED"


def test_finish_cas_notification_dedupe_and_deleted_project(data):
    value = policy(data)
    install(data, value)
    with data.factory.begin() as db:
        run, _, _ = claim_schedule(db, data.now, value.id)
    with data.factory.begin() as db:
        assert finish(db, run.id, run.owner_token, value, data.now, state="failed", result={}, error_code="SYNTHETIC")
        assert not finish(db, run.id, run.owner_token, value, data.now, state="succeeded", result={})
    with data.factory() as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(NotificationEvent)
                .where(NotificationEvent.project_id == data.project.id)
            )
            == 1
        )
    other = policy(data)
    install(data, other)
    with data.factory.begin() as db:
        second, _, _ = claim_schedule(db, data.now, other.id)
        db.delete(db.get(Project, data.project.id))
    with data.factory.begin() as db:
        assert finish(
            db, second.id, second.owner_token, other, data.now, state="failed", result={}, error_code="SYNTHETIC"
        )


def test_abandoned_backup_disables_retry_and_history_prunes_only_old_terminal(data):
    draft = policy(data, operation="reconcile_plan", retention=None, reconcile={})
    with data.factory.begin() as db:
        plan = save_plan(db, draft, {}, "d" * 64, data.now)
    with data.factory.begin() as db:
        approve_plan(db, plan.id, "d" * 64, "operator", data.now)
    value = policy(
        data, operation="reconcile_apply", retention=None, reconcile={}, allow_destructive=True, plan_id=str(plan.id)
    )
    install(data, value)
    with data.factory.begin() as db:
        run, _, _ = claim_schedule(db, data.now, value.id)
    with data.factory.begin() as db:
        assert recover_abandoned(db, data.now + timedelta(seconds=31)) >= 1
        assert db.get(MaintenanceRun, run.id).state == "abandoned"
        assert not db.get(MaintenanceSchedule, value.id).enabled
    with data.factory.begin() as db:
        db.execute(
            update(MaintenanceRun).where(MaintenanceRun.id == run.id).values(created_at=data.now - timedelta(days=100))
        )
    with data.factory.begin() as db:
        assert prune_run_history(db, db.get(MaintenanceSchedule, value.id), data.now) == 1


def test_stale_backup_events_are_stable_and_include_never_successful(data):
    draft = policy(
        data,
        operation="backup",
        retention=None,
        enabled=False,
        backup={
            "compose_project": "synthetic",
            "compose_file": "/unused",
            "env_file": "/unused",
            "backup_root": "/unused",
            "maintenance_base_url": "http://localhost",
            "expected_host": "test.example",
            "stale_after_hours": 1,
        },
    )
    with data.factory.begin() as db:
        plan = save_plan(db, draft, {}, "e" * 64, data.now)
    value = SchedulePolicy.model_validate_json(
        canonical({**draft.public_dict(), "enabled": True, "allow_disruptive_backup": True, "plan_id": str(plan.id)})
    )
    install(data, value)
    with data.factory.begin() as db:
        row = db.get(MaintenanceSchedule, value.id)
        row.created_at = data.now - timedelta(hours=2)
    with data.factory.begin() as db:
        assert evaluate_backup_staleness(db, data.now) >= 1
        evaluate_backup_staleness(db, data.now)
    with data.factory() as db:
        events = db.scalars(
            select(NotificationEvent).where(
                NotificationEvent.project_id == data.project.id, NotificationEvent.kind == "backup_stale"
            )
        ).all()
        assert len(events) == 1 and events[0].payload["last_success_at"] is None
