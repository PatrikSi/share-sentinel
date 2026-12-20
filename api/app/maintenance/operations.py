"""Private fixed-operation subprocess boundary for the local maintenance runner."""

import json
import os
import signal
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg

from app.maintenance import prune_runs, reconcile_artifacts
from app.maintenance.lifecycle_policy import SchedulePolicy, approval_inputs, canonical, fingerprint
from app.maintenance.lifecycle_service import MaintenanceError


def connection():
    value = os.getenv("DATABASE_URL", "").replace("postgresql+psycopg://", "postgresql://", 1)
    if not value:
        raise MaintenanceError("DATABASE_URL_REQUIRED")
    result = psycopg.connect(value, connect_timeout=10, application_name="share-sentinel-operator-operation")
    result.execute("SET statement_timeout = '10min'")
    result.execute("SET lock_timeout = '5s'")
    result.commit()
    return result


def retention_arguments(policy: SchedulePolicy, plan: dict | None) -> list[str]:
    options = policy.retention
    arguments = [
        "--json",
        "--storage-path",
        policy.storage_path,
        "--min-age-days",
        str(options.min_age_days),
        "--max-delete",
        str(options.max_delete),
        "--preserve-newest-per-project",
        str(options.preserve_newest_per_project),
        "--preserve-newest-per-source",
        str(options.preserve_newest_per_source),
    ]
    arguments += ["--project-id", str(options.project_id)] if options.project_id else ["--all-projects"]
    if policy.operation == "retention_apply":
        if not plan or not policy.allow_destructive:
            raise MaintenanceError("APPROVED_PLAN_REQUIRED")
        arguments += ["--apply", "--confirm", prune_runs.APPLY_CONFIRMATION, "--reviewed-plan-sha256", plan["sha256"]]
    return arguments


def storage_root(policy: SchedulePolicy) -> Path:
    root = Path(policy.storage_path).absolute()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    descriptor = os.open(root, flags)
    try:
        if not stat.S_ISDIR(os.fstat(descriptor).st_mode):
            raise MaintenanceError("STORAGE_ROOT_UNAVAILABLE")
    finally:
        os.close(descriptor)
    return root


def _candidate_dict(candidate: reconcile_artifacts.Candidate) -> dict:
    return {
        **candidate.public_dict(),
        "device": candidate.device,
        "inode": candidate.inode,
        "modified_ns": candidate.modified_ns,
    }


def reconciliation_plan(policy: SchedulePolicy) -> dict:
    root, options = storage_root(policy), policy.reconcile
    with connection() as db:
        rows = db.execute(
            "SELECT artifact_key FROM scan_runs WHERE artifact_key IS NOT NULL LIMIT %s", (options.max_references + 1,)
        ).fetchall()
        if len(rows) > options.max_references:
            raise MaintenanceError("ARTIFACT_REFERENCE_LIMIT_EXCEEDED")
        referenced = {reconcile_artifacts._safe_key(str(row[0])) for row in rows}
        orphans, multipart, missing, recent = reconcile_artifacts.scan_candidates(
            root,
            referenced,
            cutoff=datetime.now(UTC) - timedelta(hours=options.min_age_hours),
            max_entries=options.max_scan_files,
        )
    selected = sorted(orphans + multipart, key=lambda item: (item.modified_at, item.key))[: options.max_delete]
    candidates = [_candidate_dict(candidate) for candidate in selected]
    bound = {"policy": approval_inputs(policy), "candidates": candidates}
    return {
        "applied": False,
        "plan_sha256": fingerprint(bound),
        "candidates": candidates,
        "counts": {
            "selected": len(selected),
            "eligible": len(orphans) + len(multipart),
            "missing_references": len(missing),
            "recent_unreferenced": recent,
        },
        "selection_truncated": len(orphans) + len(multipart) > len(selected),
        "missing_reference_sample": missing[:50],
    }


def reconciliation_apply(policy: SchedulePolicy, plan: dict) -> dict:
    root, options = storage_root(policy), policy.reconcile
    records = plan["details"]["candidates"]
    if not policy.allow_destructive or len(records) > options.max_delete:
        raise MaintenanceError("APPROVED_PLAN_REQUIRED")
    if fingerprint({"policy": approval_inputs(policy), "candidates": records}) != plan["sha256"]:
        raise MaintenanceError("RECONCILIATION_PLAN_CHANGED")
    candidates = []
    cutoff = datetime.now(UTC) - timedelta(hours=options.min_age_hours)
    age_skipped = 0
    for record in records:
        key = reconcile_artifacts._safe_key(record["key"])
        if record["category"] not in {"orphan", "stale_multipart"}:
            raise MaintenanceError("INVALID_RECONCILIATION_CANDIDATE")
        modified = datetime.fromisoformat(record["modified_at"])
        if modified.tzinfo is None or modified > cutoff:
            age_skipped += 1
            continue
        candidates.append(
            reconcile_artifacts.Candidate(
                category=record["category"],
                key=key,
                path=root / key,
                size_bytes=record["size_bytes"],
                modified_at=modified,
                device=record["device"],
                inode=record["inode"],
                modified_ns=record["modified_ns"],
            )
        )
    with connection() as db:
        deleted, skipped = reconcile_artifacts.delete_candidates(db, candidates, root=root, limit=options.max_delete)
    return {
        "applied": True,
        "plan_sha256": plan["sha256"],
        "deleted_count": len(deleted),
        "skipped_count": len(skipped) + age_skipped,
        "deleted_key_sha256": fingerprint({"keys": deleted}),
        "skipped_key_sha256": fingerprint({"keys": skipped}),
        "reconcile_required": bool(skipped or age_skipped),
    }


def main() -> int:
    def interrupted(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    raw = sys.stdin.buffer.read(2097153)
    if len(raw) > 2097152:
        print(json.dumps({"error_code": "OPERATION_INPUT_LIMIT"}))
        return 2
    try:
        message = json.loads(raw)
        if set(message) != {"policy", "plan", "run_id"}:
            raise MaintenanceError("INVALID_OPERATION_INPUT")
        policy = SchedulePolicy.model_validate_json(canonical(message["policy"]))
        if policy.operation.startswith("retention_"):
            return prune_runs.main(retention_arguments(policy, message["plan"]))
        if policy.operation == "reconcile_plan":
            result = reconciliation_plan(policy)
        elif policy.operation == "reconcile_apply":
            result = reconciliation_apply(policy, message["plan"])
        elif policy.operation in {"backup", "restore_validate"}:
            from app.maintenance.backup import execute_backup_operation

            result = execute_backup_operation(policy, message["plan"], message["run_id"])
        else:
            raise MaintenanceError("UNSUPPORTED_OPERATION")
        if len(canonical(result)) > 1048576:
            raise MaintenanceError("OPERATION_RESULT_LIMIT")
        print(canonical(result).decode("ascii"))
        return 3 if result.get("reconcile_required") else 0
    except MaintenanceError as exc:
        print(json.dumps({"error_code": exc.code}))
        return 2
    except KeyboardInterrupt:
        print(json.dumps({"error_code": "OPERATOR_INTERRUPTED"}))
        return 143
    except Exception:
        # Connection/driver exception strings can contain credentials and paths.
        print(json.dumps({"error_code": "MAINTENANCE_OPERATION_FAILED"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
