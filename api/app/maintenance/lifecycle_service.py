"""Durable operator approvals, claims, heartbeat fencing and safe notifications."""

import secrets
import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, exists, select, update
from sqlalchemy.orm import Session

from app.maintenance.lifecycle_models import MaintenancePlan, MaintenanceRun, MaintenanceSchedule
from app.maintenance.lifecycle_policy import (
    DESTRUCTIVE,
    OperatorPolicy,
    SchedulePolicy,
    approval_inputs,
    canonical,
    fingerprint,
)
from app.models import Project
from app.services.notification_queue import enqueue, utc

LEASE_SECONDS = 30


class MaintenanceError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def parsed_policy(value: dict) -> SchedulePolicy:
    return SchedulePolicy.model_validate_json(canonical(value))


def configure(db: Session, policy: OperatorPolicy, confirmation: str | None, now: datetime) -> dict:
    serialized = {"version": 1, "schedules": [item.public_dict() for item in policy.schedules]}
    digest = fingerprint(serialized)
    summary = {
        "policy_sha256": digest,
        "schedules": len(policy.schedules),
        "enabled": sum(item.enabled for item in policy.schedules),
        "applied": False,
    }
    if confirmation is None:
        return summary
    if not secrets.compare_digest(confirmation, digest):
        raise MaintenanceError("POLICY_CONFIRMATION_MISMATCH")
    notify_ids = {project for item in policy.schedules for project in item.notify_projects}
    existing_projects = (
        set(db.execute(select(Project.id).where(Project.id.in_(notify_ids))).scalars()) if notify_ids else set()
    )
    if existing_projects != notify_ids:
        raise MaintenanceError("NOTIFICATION_PROJECT_UNAVAILABLE")
    ids = {item.id for item in policy.schedules}
    # Import is a complete declared policy: omitted schedules are disabled.
    db.execute(
        update(MaintenanceSchedule)
        .where(MaintenanceSchedule.id.not_in(ids))
        .values(enabled=False, updated_at=now, revision=MaintenanceSchedule.revision + 1)
    )
    for item in policy.schedules:
        row = db.execute(
            select(MaintenanceSchedule).where(MaintenanceSchedule.id == item.id).with_for_update()
        ).scalar_one_or_none()
        if row is None:
            row = MaintenanceSchedule(id=item.id, next_due_at=now, revision=1)
            db.add(row)
        elif row.policy != item.public_dict() or row.enabled != item.enabled:
            row.revision += 1
        row.label, row.operation = item.label, item.operation
        row.policy, row.policy_sha256 = item.public_dict(), fingerprint(item.public_dict())
        row.enabled, row.interval_seconds, row.updated_at = item.enabled, item.interval_seconds, now
    summary["applied"] = True
    return summary


def save_plan(
    db: Session, policy: SchedulePolicy, details: dict, plan_sha256: str, now: datetime, *, valid_hours: int = 24
) -> MaintenancePlan:
    if not 1 <= valid_hours <= 168 or len(canonical(details)) > 1048576:
        raise MaintenanceError("PLAN_LIMIT_EXCEEDED")
    if len(plan_sha256) != 64 or any(char not in "0123456789abcdef" for char in plan_sha256):
        raise MaintenanceError("INVALID_PLAN_FINGERPRINT")
    row = MaintenancePlan(
        id=uuid.uuid4(),
        operation=policy.operation.split("_", 1)[0],
        project_id=policy.retention.project_id if policy.retention else None,
        plan_sha256=plan_sha256,
        policy=approval_inputs(policy),
        details=details,
        state="planned",
        created_at=now,
        expires_at=now + timedelta(hours=valid_hours),
    )
    db.add(row)
    return row


def approve_plan(db: Session, plan_id: uuid.UUID, confirmation: str, operator: str, now: datetime) -> dict:
    if not operator.strip() or len(operator) > 120 or any(ord(char) < 32 or ord(char) == 127 for char in operator):
        raise MaintenanceError("INVALID_OPERATOR_LABEL")
    row = db.execute(
        select(MaintenancePlan).where(MaintenancePlan.id == plan_id).with_for_update()
    ).scalar_one_or_none()
    if row is None:
        raise MaintenanceError("PLAN_NOT_FOUND")
    if row.state not in {"planned", "approved"} or utc(row.expires_at) <= now:
        raise MaintenanceError("PLAN_UNAVAILABLE_OR_EXPIRED")
    if not secrets.compare_digest(confirmation, row.plan_sha256):
        raise MaintenanceError("PLAN_CONFIRMATION_MISMATCH")
    row.state, row.approved_at, row.approved_by = "approved", now, operator.strip()
    return {
        "id": str(row.id),
        "state": row.state,
        "plan_sha256": row.plan_sha256,
        "expires_at": utc(row.expires_at).isoformat(),
    }


def approved_plan(db: Session, policy: SchedulePolicy, now: datetime) -> MaintenancePlan | None:
    if policy.operation not in DESTRUCTIVE and policy.operation != "backup":
        return None
    row = db.execute(
        select(MaintenancePlan).where(MaintenancePlan.id == policy.plan_id).with_for_update()
    ).scalar_one_or_none()
    if row is None or row.state != "approved" or utc(row.expires_at) <= now:
        raise MaintenanceError("APPROVED_PLAN_REQUIRED")
    if row.policy != approval_inputs(policy):
        raise MaintenanceError("APPROVED_PLAN_SCOPE_CHANGED")
    return row


def claim_schedule(db: Session, now: datetime, schedule_id: uuid.UUID | None = None):
    query = select(MaintenanceSchedule).where(MaintenanceSchedule.enabled.is_(True))
    query = (
        query.where(MaintenanceSchedule.id == schedule_id)
        if schedule_id
        else query.where(MaintenanceSchedule.next_due_at <= now)
    )
    schedule = db.execute(
        query.order_by(MaintenanceSchedule.next_due_at, MaintenanceSchedule.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    ).scalar_one_or_none()
    if schedule is None:
        return None
    policy = parsed_policy(schedule.policy)
    if fingerprint(policy.public_dict()) != schedule.policy_sha256 or not policy.enabled:
        raise MaintenanceError("STORED_POLICY_CHANGED")
    if db.execute(
        select(MaintenanceRun.id).where(MaintenanceRun.schedule_id == schedule.id, MaintenanceRun.state == "running")
    ).first():
        return None
    guard_error = None
    try:
        plan = approved_plan(db, policy, now)
    except MaintenanceError as exc:
        plan, guard_error = None, exc.code
    run = MaintenanceRun(
        id=uuid.uuid4(),
        schedule_id=schedule.id,
        plan_id=plan.id if plan else None,
        operation=policy.operation,
        policy_sha256=schedule.policy_sha256,
        state="running",
        schedule_revision=schedule.revision,
        policy_snapshot=policy.public_dict(),
        owner_token=uuid.uuid4(),
        lease_until=now + timedelta(seconds=LEASE_SECONDS),
        heartbeat_at=now,
        created_at=now,
        result={},
    )
    db.add(run)
    schedule.next_due_at = now + timedelta(seconds=schedule.interval_seconds)
    if guard_error:
        run.state, run.finished_at, run.error_code = "failed", now, guard_error
        run.result = {"guard_rejected": True, "operation_started": False}
        notify(
            db,
            policy,
            key=f"maintenance-admission:{schedule.id}:{schedule.policy_sha256}:{guard_error}",
            kind="maintenance_failed",
            payload={"schedule_id": str(schedule.id), "operation": policy.operation, "error_code": guard_error},
            now=now,
        )
    # One reviewed deletion set authorizes one attempt, including partial work.
    if plan and policy.operation in DESTRUCTIVE:
        plan.state = "applied"
        schedule.enabled = False
    return run, policy, ({"id": str(plan.id), "sha256": plan.plan_sha256, "details": plan.details} if plan else None)


def heartbeat(db: Session, run_id: uuid.UUID, owner: uuid.UUID, policy: SchedulePolicy, now: datetime) -> bool:
    # Consumed destructive schedules are intentionally disabled by the claim.
    current_policy = exists(
        select(MaintenanceSchedule.id).where(
            MaintenanceSchedule.id == MaintenanceRun.schedule_id,
            MaintenanceSchedule.revision == MaintenanceRun.schedule_revision,
            MaintenanceSchedule.policy_sha256 == fingerprint(policy.public_dict()),
            MaintenanceSchedule.enabled.is_(True) if policy.operation not in DESTRUCTIVE else True,
        )
    )
    result = db.execute(
        update(MaintenanceRun)
        .where(
            MaintenanceRun.id == run_id,
            MaintenanceRun.owner_token == owner,
            MaintenanceRun.state == "running",
            current_policy,
            MaintenanceRun.lease_until > now,
        )
        .values(heartbeat_at=now, lease_until=now + timedelta(seconds=LEASE_SECONDS))
    )
    return result.rowcount == 1


def notify(db: Session, policy: SchedulePolicy, *, key: str, kind: str, payload: dict, now: datetime) -> None:
    # Lock only extant project keys so a deleted notification project cannot
    # roll back completion after irreversible filesystem/database work.
    projects = db.execute(
        select(Project.id).where(Project.id.in_(policy.notify_projects)).with_for_update(read=True, key_share=True)
    ).scalars()
    for project_id in projects:
        enqueue(db, project_id=project_id, event_key=key, kind=kind, payload=payload, now=now)


def finish(
    db: Session,
    run_id: uuid.UUID,
    owner: uuid.UUID,
    policy: SchedulePolicy,
    now: datetime,
    *,
    state: str,
    result: dict,
    error_code: str | None = None,
) -> bool:
    if state not in {"succeeded", "failed", "interrupted"} or len(canonical(result)) > 1048576:
        raise MaintenanceError("INVALID_RUN_RESULT")
    run = db.execute(
        select(MaintenanceRun)
        .where(
            MaintenanceRun.id == run_id,
            MaintenanceRun.owner_token == owner,
            MaintenanceRun.state == "running",
            MaintenanceRun.lease_until > now,
        )
        .with_for_update()
    ).scalar_one_or_none()
    if run is None:
        return False
    run.state, run.finished_at, run.result, run.error_code = state, now, result, error_code
    if state != "succeeded":
        notify(
            db,
            policy,
            key=f"maintenance:{run.id}:{state}",
            kind="maintenance_failed",
            payload={"run_id": str(run.id), "operation": run.operation, "state": state, "error_code": error_code},
            now=now,
        )
    return True


def recover_abandoned(db: Session, now: datetime) -> int:
    runs = (
        db.execute(
            select(MaintenanceRun)
            .where(MaintenanceRun.state == "running", MaintenanceRun.lease_until <= now)
            .order_by(MaintenanceRun.id)
            .limit(100)
            .with_for_update(skip_locked=True)
        )
        .scalars()
        .all()
    )
    for run in runs:
        run.state, run.finished_at, run.error_code = "abandoned", now, "OWNER_LEASE_EXPIRED"
        run.result = {"needs_operator_review": True, "automatic_destructive_retry": False}
        schedule = db.get(MaintenanceSchedule, run.schedule_id) if run.schedule_id else None
        if schedule:
            policy = parsed_policy(run.policy_snapshot)
            notify(
                db,
                policy,
                key=f"maintenance:{run.id}:abandoned",
                kind="maintenance_failed",
                payload={
                    "run_id": str(run.id),
                    "operation": run.operation,
                    "state": "abandoned",
                    "error_code": "OWNER_LEASE_EXPIRED",
                },
                now=now,
            )
            if (
                policy.operation in DESTRUCTIVE or policy.operation == "backup"
            ) and schedule.policy_sha256 == run.policy_sha256:
                schedule.enabled = False
    return len(runs)


def evaluate_backup_staleness(db: Session, now: datetime) -> int:
    schedules = (
        db.execute(
            select(MaintenanceSchedule)
            .where(MaintenanceSchedule.enabled.is_(True), MaintenanceSchedule.operation == "backup")
            .order_by(MaintenanceSchedule.id)
            .limit(20)
        )
        .scalars()
        .all()
    )
    count = 0
    for schedule in schedules:
        policy = parsed_policy(schedule.policy)
        latest = db.execute(
            select(MaintenanceRun.finished_at)
            .where(MaintenanceRun.schedule_id == schedule.id, MaintenanceRun.state == "succeeded")
            .order_by(MaintenanceRun.finished_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        reference = utc(latest or schedule.created_at)
        if now <= reference + timedelta(hours=policy.backup.stale_after_hours):
            continue
        notify(
            db,
            policy,
            key=f"backup-stale:{schedule.id}:{reference.isoformat()}",
            kind="backup_stale",
            payload={
                "schedule_id": str(schedule.id),
                "last_success_at": utc(latest).isoformat() if latest else None,
                "threshold_hours": policy.backup.stale_after_hours,
            },
            now=now,
        )
        count += 1
    return count


def prune_run_history(db: Session, schedule: MaintenanceSchedule, now: datetime) -> int:
    policy = parsed_policy(schedule.policy)
    ids = (
        db.execute(
            select(MaintenanceRun.id)
            .where(
                MaintenanceRun.schedule_id == schedule.id,
                MaintenanceRun.state != "running",
                MaintenanceRun.created_at < now - timedelta(days=policy.history_days),
            )
            .order_by(MaintenanceRun.created_at)
            .limit(100)
            .with_for_update(skip_locked=True)
        )
        .scalars()
        .all()
    )
    if ids:
        db.execute(delete(MaintenanceRun).where(MaintenanceRun.id.in_(ids)))
    return len(ids)
