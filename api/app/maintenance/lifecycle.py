"""Local operator policy, reviewed maintenance jobs and durable recovery status.

This command has no HTTP execution endpoint. Run it in an operator-owned Python
environment; only backup/restore coordination needs local Docker administration.
"""

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.maintenance.lifecycle_models import MaintenancePlan, MaintenanceRun, MaintenanceSchedule
from app.maintenance.lifecycle_policy import SchedulePolicy, canonical, load_policy
from app.maintenance.lifecycle_service import (
    MaintenanceError,
    approve_plan,
    claim_schedule,
    configure,
    evaluate_backup_staleness,
    finish,
    heartbeat,
    parsed_policy,
    prune_run_history,
    recover_abandoned,
    save_plan,
)

GLOBAL_LOCK = int.from_bytes(hashlib.sha256(b"share-sentinel:operator-lifecycle").digest()[:8], "big", signed=True)
MAX_REPORT_BYTES = 1048576


def interrupt_handler(signum, frame):
    raise KeyboardInterrupt


def factory():
    url = os.getenv("DATABASE_URL", "")
    if not url:
        raise MaintenanceError("DATABASE_URL_REQUIRED")
    if url.startswith("postgresql://"):
        url = url.replace("postgresql://", "postgresql+psycopg://", 1)
    engine = create_engine(
        url,
        pool_size=2,
        max_overflow=0,
        pool_pre_ping=True,
        connect_args={
            "application_name": "share-sentinel-operator-control",
            "connect_timeout": 10,
            "options": "-cstatement_timeout=10000 -clock_timeout=5000",
        },
    )
    return sessionmaker(bind=engine, expire_on_commit=False), engine


@contextmanager
def global_lock():
    url = os.getenv("DATABASE_URL", "").replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(
        url,
        connect_timeout=10,
        autocommit=True,
        application_name="share-sentinel-operator-lock",
        options="-cstatement_timeout=10000 -clock_timeout=5000",
    ) as db:
        if not db.execute("SELECT pg_try_advisory_lock(%s)", (GLOBAL_LOCK,)).fetchone()[0]:
            raise MaintenanceError("MAINTENANCE_ALREADY_RUNNING")
        try:
            yield
        finally:
            db.execute("SELECT pg_advisory_unlock(%s)", (GLOBAL_LOCK,))


def _terminate(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=10)


def _child_limits():
    import resource

    # Metadata operations use bounded temporary reports, not backup data files.
    resource.setrlimit(resource.RLIMIT_FSIZE, (2 * MAX_REPORT_BYTES, 2 * MAX_REPORT_BYTES))


def child_operation(policy: SchedulePolicy, plan: dict | None, run_id: uuid.UUID, pulse=None) -> tuple[int, dict]:
    request = canonical({"policy": policy.public_dict(), "plan": plan, "run_id": str(run_id)})
    if len(request) > 2097152:
        raise MaintenanceError("OPERATION_INPUT_LIMIT")
    with tempfile.TemporaryDirectory(prefix="share-sentinel-maintenance-") as temporary:
        os.chmod(temporary, 0o700)
        with open(Path(temporary) / "stdout", "w+b") as stdout, open(Path(temporary) / "stderr", "w+b") as stderr:
            os.fchmod(stdout.fileno(), 0o600)
            os.fchmod(stderr.fileno(), 0o600)
            process = subprocess.Popen(
                [sys.executable, "-m", "app.maintenance.operations"],
                stdin=subprocess.PIPE,
                stdout=stdout,
                stderr=stderr,
                start_new_session=True,
                shell=False,
                preexec_fn=_child_limits if policy.operation.startswith(("retention_", "reconcile_")) else None,
            )
            end, next_pulse = time.monotonic() + policy.timeout_seconds, time.monotonic()
            try:
                process.stdin.write(request)
                process.stdin.close()
                while process.poll() is None:
                    if time.monotonic() >= end:
                        raise MaintenanceError("OPERATION_DEADLINE_EXCEEDED")
                    if max(os.fstat(stdout.fileno()).st_size, os.fstat(stderr.fileno()).st_size) > MAX_REPORT_BYTES:
                        raise MaintenanceError("OPERATION_REPORT_LIMIT")
                    if pulse and time.monotonic() >= next_pulse:
                        if not pulse():
                            raise MaintenanceError("OPERATION_OWNERSHIP_OR_POLICY_LOST")
                        next_pulse = time.monotonic() + 5
                    time.sleep(0.1)
                stdout.seek(0)
                raw = stdout.read(MAX_REPORT_BYTES + 1)
                if len(raw) > MAX_REPORT_BYTES:
                    raise MaintenanceError("OPERATION_REPORT_LIMIT")
                try:
                    result = json.loads(raw)
                    if not isinstance(result, dict):
                        raise ValueError
                    canonical(result)
                except (ValueError, UnicodeError) as exc:
                    raise MaintenanceError("OPERATION_RESULT_UNAVAILABLE") from exc
                return process.returncode, result
            finally:
                _terminate(process)


def _capture_plan(session_factory, schedule_id: uuid.UUID, valid_hours: int) -> dict:
    with session_factory() as db:
        schedule = db.get(MaintenanceSchedule, schedule_id)
        if schedule is None:
            raise MaintenanceError("SCHEDULE_NOT_FOUND")
        policy = parsed_policy(schedule.policy)
    if policy.operation in {"retention_apply", "reconcile_apply"}:
        value = policy.public_dict()
        value.update(operation=policy.operation.replace("_apply", "_plan"), enabled=False, plan_id=None)
        policy = SchedulePolicy.model_validate_json(canonical(value))
    if policy.operation == "backup":
        from app.maintenance.backup import capture_plan

        details = capture_plan(policy)
    elif policy.operation in {"retention_plan", "reconcile_plan"}:
        code, details = child_operation(policy, None, uuid.uuid4())
        if code:
            raise MaintenanceError(details.get("error_code", "PLAN_FAILED"))
    else:
        raise MaintenanceError("OPERATION_HAS_NO_APPROVAL_PLAN")
    with session_factory.begin() as db:
        plan = save_plan(db, policy, details, details["plan_sha256"], datetime.now(UTC), valid_hours=valid_hours)
    return {
        "id": str(plan.id),
        "state": plan.state,
        "plan_sha256": plan.plan_sha256,
        "expires_at": plan.expires_at.isoformat(),
        "details": details,
    }


def execute_claim(session_factory, claim) -> dict:
    run, policy, plan = claim
    if run.state != "running":
        return {"run_id": str(run.id), "state": run.state, "error_code": run.error_code}

    def pulse():
        with session_factory.begin() as db:
            return heartbeat(db, run.id, run.owner_token, policy, datetime.now(UTC))

    state, error, result = "failed", None, {}
    try:
        code, result = child_operation(policy, plan, run.id, pulse)
        if not code:
            state = "succeeded"
        elif code == 3:
            error = "COMMITTED_WORK_REQUIRES_RECONCILIATION"
        else:
            error = result.get("error_code", "OPERATION_FAILED_REVIEW_AUDIT")
        if policy.operation in {"retention_plan", "reconcile_plan"} and not code:
            with session_factory.begin() as db:
                created = save_plan(db, policy, result, result["plan_sha256"], datetime.now(UTC))
            result = {
                "plan_id": str(created.id),
                "plan_sha256": created.plan_sha256,
                "selected_count": result.get("selected_count", result.get("counts", {}).get("selected")),
            }
    except MaintenanceError as exc:
        error = exc.code
    except (KeyboardInterrupt, SystemExit):
        state, error = "interrupted", "OPERATOR_INTERRUPTED"
    except Exception:
        error = "MAINTENANCE_CONTROL_FAILED"
    if plan:
        result.update(reviewed_plan_id=plan["id"], reviewed_plan_sha256=plan["sha256"])
    with session_factory.begin() as db:
        published = finish(
            db, run.id, run.owner_token, policy, datetime.now(UTC), state=state, result=result, error_code=error
        )
    if not published:
        raise MaintenanceError("RESULT_LEASE_LOST_REVIEW_DURABLE_WORK")
    return {"run_id": str(run.id), "state": state, "error_code": error, "result": result}


def tick(session_factory, *, schedule_id: uuid.UUID | None = None, max_jobs: int = 3) -> list[dict]:
    outcomes = []
    with global_lock():
        with session_factory.begin() as db:
            recover_abandoned(db, datetime.now(UTC))
            evaluate_backup_staleness(db, datetime.now(UTC))
        for _ in range(max_jobs):
            with session_factory.begin() as db:
                claim = claim_schedule(db, datetime.now(UTC), schedule_id)
            if claim is None:
                break
            outcomes.append(execute_claim(session_factory, claim))
            with session_factory.begin() as db:
                schedule = db.get(MaintenanceSchedule, claim[1].id)
                if schedule:
                    prune_run_history(db, schedule, datetime.now(UTC))
            if schedule_id:
                break
    return outcomes


def main(argv: list[str] | None = None) -> int:
    previous_sigterm = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, interrupt_handler)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    configure_parser = commands.add_parser("configure", help="Plan/import a complete operator policy")
    configure_parser.add_argument("--policy-file", type=Path, required=True)
    configure_parser.add_argument("--confirm-policy-sha256")
    plan_parser = commands.add_parser("plan", help="Create a non-destructive reviewed candidate plan")
    plan_parser.add_argument("--schedule-id", type=uuid.UUID, required=True)
    plan_parser.add_argument("--valid-hours", type=int, default=24)
    approve = commands.add_parser("approve", help="Approve one exact plan without executing it")
    approve.add_argument("--plan-id", type=uuid.UUID, required=True)
    approve.add_argument("--plan-sha256", required=True)
    approve.add_argument("--operator", required=True)
    tick_parser = commands.add_parser("tick", help="Run at most three due jobs; suitable for an operator timer")
    tick_parser.add_argument("--schedule-id", type=uuid.UUID)
    history = commands.add_parser("history", help="Read bounded durable execution history")
    history.add_argument("--limit", type=int, default=20, choices=range(1, 101))
    history.add_argument("--schedule-id", type=uuid.UUID)
    resume = commands.add_parser(
        "resume-backup-source", help="Explicitly resume only saved previously-running source containers"
    )
    resume.add_argument("--run-id", type=uuid.UUID, required=True)
    resume.add_argument("--plan-sha256", required=True)
    cleanup = commands.add_parser(
        "cleanup-validation", help="Remove only labelled disposable resources recorded in one backup"
    )
    cleanup.add_argument("--schedule-id", type=uuid.UUID, required=True)
    cleanup.add_argument("--backup-id", type=uuid.UUID, required=True)
    args = parser.parse_args(argv)
    session_factory = engine = None
    try:
        session_factory, engine = factory()
        now = datetime.now(UTC)
        if args.command == "configure":
            policy = load_policy(args.policy_file)
            with session_factory.begin() as db:
                output = configure(db, policy, args.confirm_policy_sha256, now)
        elif args.command == "plan":
            with global_lock():
                output = _capture_plan(session_factory, args.schedule_id, args.valid_hours)
        elif args.command == "approve":
            with session_factory.begin() as db:
                output = approve_plan(db, args.plan_id, args.plan_sha256, args.operator, now)
        elif args.command == "tick":
            output = {"runs": tick(session_factory, schedule_id=args.schedule_id)}
        elif args.command == "resume-backup-source":
            from app.maintenance.backup import resume_source

            with global_lock(), session_factory.begin() as db:
                run = db.get(MaintenanceRun, args.run_id)
                plan = db.get(MaintenancePlan, run.plan_id) if run and run.plan_id else None
                if not run or not plan or run.operation != "backup" or run.state == "running":
                    raise MaintenanceError("BACKUP_SOURCE_RECOVERY_UNAVAILABLE")
                output = resume_source(parsed_policy(run.policy_snapshot), plan.details, run.id, args.plan_sha256)
                run.result = {**run.result, **output, "source_resume_required": False}
        elif args.command == "cleanup-validation":
            from app.maintenance.backup import cleanup_recorded_resources

            with global_lock(), session_factory() as db:
                schedule = db.get(MaintenanceSchedule, args.schedule_id)
                if not schedule or schedule.operation not in {"backup", "restore_validate"}:
                    raise MaintenanceError("BACKUP_SCHEDULE_REQUIRED")
                output = cleanup_recorded_resources(parsed_policy(schedule.policy), args.backup_id)
        else:
            with session_factory() as db:
                query = (
                    select(MaintenanceRun)
                    .order_by(MaintenanceRun.created_at.desc(), MaintenanceRun.id.desc())
                    .limit(args.limit)
                )
                if args.schedule_id:
                    query = query.where(MaintenanceRun.schedule_id == args.schedule_id)
                rows = db.execute(query).scalars().all()
                output = {
                    "items": [
                        {
                            "id": str(row.id),
                            "schedule_id": str(row.schedule_id) if row.schedule_id else None,
                            "operation": row.operation,
                            "state": row.state,
                            "error_code": row.error_code,
                            "created_at": row.created_at.isoformat(),
                            "finished_at": row.finished_at.isoformat() if row.finished_at else None,
                            "lease_expired": row.state == "running" and row.lease_until <= now,
                            "policy_sha256": row.policy_sha256,
                            "result": row.result,
                        }
                        for row in rows
                    ]
                }
        print(canonical(output).decode("ascii"))
        return 1 if args.command == "tick" and any(row["state"] != "succeeded" for row in output["runs"]) else 0
    except MaintenanceError as exc:
        print(
            json.dumps(
                {"error_code": exc.code, "message": "Review the durable history and operator policy before retrying."}
            )
        )
        return 2
    except KeyboardInterrupt:
        print(
            json.dumps(
                {
                    "error_code": "OPERATOR_INTERRUPTED",
                    "message": "Review history and any saved source state before retrying.",
                }
            )
        )
        return 130
    except Exception:
        print(
            json.dumps(
                {
                    "error_code": "MAINTENANCE_CONTROL_UNAVAILABLE",
                    "message": "Verify database/schema, policy and storage prerequisites.",
                }
            )
        )
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
