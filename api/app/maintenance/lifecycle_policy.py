"""Strict operator-owned inputs. Policies cannot contain commands or SQL."""

import hashlib
import json
import os
import stat
import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

OPERATIONS = Literal[
    "retention_plan", "retention_apply", "reconcile_plan", "reconcile_apply", "backup", "restore_validate"
]
DESTRUCTIVE = frozenset({"retention_apply", "reconcile_apply"})


class RetentionOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project_id: uuid.UUID | None = None
    all_projects: bool = False
    min_age_days: int = Field(default=90, ge=1, le=3650)
    max_delete: int = Field(default=100, ge=1, le=1000)
    preserve_newest_per_project: int = Field(default=5, ge=1, le=1000)
    preserve_newest_per_source: int = Field(default=2, ge=1, le=1000)

    @model_validator(mode="after")
    def explicit_scope(self):
        if (self.project_id is None) == (not self.all_projects):
            raise ValueError("Choose exactly one explicit project_id or all_projects scope")
        return self


class ReconcileOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    min_age_hours: float = Field(default=24, ge=1, le=8760)
    max_delete: int = Field(default=1000, ge=1, le=10000)
    max_scan_files: int = Field(default=100000, ge=1, le=1000000)
    max_references: int = Field(default=100000, ge=1, le=1000000)


class BackupOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    compose_project: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$")
    compose_file: str = Field(min_length=1, max_length=4096)
    env_file: str = Field(min_length=1, max_length=4096)
    backup_root: str = Field(min_length=1, max_length=4096)
    maintenance_base_url: str = Field(min_length=1, max_length=2048)
    expected_host: str = Field(min_length=1, max_length=253)
    max_files: int = Field(default=100000, ge=1, le=1000000)
    max_bytes: int = Field(default=10737418240, ge=1048576, le=1099511627776)
    stale_after_hours: int = Field(default=48, ge=1, le=8760)
    validate_resumed_ingestion: bool = False
    restore_postgres_memory_mib: int = Field(default=2048, ge=512, le=32768)
    restore_redis_memory_mib: int = Field(default=512, ge=128, le=8192)
    copy_memory_mib: int = Field(default=512, ge=128, le=2048)
    validation_cpus: int = Field(default=2, ge=1, le=8)
    postgres_image_id: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    # This is an operator assertion about alternate ingress/collectors; a probe
    # cannot prove their absence. It is never inferred from elapsed time.
    external_writers_paused: bool = False
    ingress_maintenance_confirmed: bool = False


class SchedulePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: uuid.UUID
    label: str = Field(min_length=1, max_length=120, pattern=r"^[^\x00-\x1f\x7f]+$")
    operation: OPERATIONS
    enabled: bool = False
    allow_destructive: bool = False
    allow_disruptive_backup: bool = False
    interval_seconds: int = Field(default=86400, ge=900, le=31536000)
    timeout_seconds: int = Field(default=900, ge=30, le=7200)
    history_days: int = Field(default=90, ge=7, le=365)
    notify_projects: list[uuid.UUID] = Field(default_factory=list, max_length=20)
    storage_path: str = Field(default="/artifacts", min_length=1, max_length=4096)
    plan_id: uuid.UUID | None = None
    retention: RetentionOptions | None = None
    reconcile: ReconcileOptions | None = None
    backup: BackupOptions | None = None
    backup_id: uuid.UUID | None = None
    backup_manifest_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def operation_contract(self):
        if len(set(self.notify_projects)) != len(self.notify_projects):
            raise ValueError("notify_projects must not contain duplicates")
        if self.operation.startswith("retention_") and self.retention is None:
            raise ValueError("Retention operations require an explicit bounded retention policy")
        if self.operation.startswith("reconcile_") and self.reconcile is None:
            raise ValueError("Reconciliation operations require an explicit bounded reconciliation policy")
        if self.enabled and self.operation in DESTRUCTIVE and (not self.allow_destructive or self.plan_id is None):
            raise ValueError("Destructive operations require explicit opt-in and a reviewed plan_id")
        if self.operation in {"backup", "restore_validate"} and self.backup is None:
            raise ValueError("Backup operations require explicit deployment/storage policy")
        if self.enabled and self.operation == "backup" and (not self.allow_disruptive_backup or self.plan_id is None):
            raise ValueError("A cold backup requires explicit disruptive-operation opt-in and a reviewed plan_id")
        if (
            self.enabled
            and self.operation == "restore_validate"
            and (self.backup_id is None or self.backup_manifest_sha256 is None)
        ):
            raise ValueError("Restore validation requires a backup_id and independently retained manifest SHA256")
        return self

    def public_dict(self) -> dict:
        value = json.loads(self.model_dump_json())
        if value.get("backup") is not None and value["backup"].get("postgres_image_id") is None:
            value["backup"].pop("postgres_image_id", None)
        return value


class OperatorPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[1] = 1
    schedules: list[SchedulePolicy] = Field(max_length=20)

    @model_validator(mode="after")
    def unique_schedules(self):
        if len({schedule.id for schedule in self.schedules}) != len(self.schedules):
            raise ValueError("Schedule IDs must be unique")
        return self


def canonical(value: dict) -> bytes:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def fingerprint(value: dict) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def load_policy(path: Path) -> OperatorPolicy:
    descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid not in {0, os.geteuid()}:
            raise ValueError("Operator policy must be a trusted-owner regular mode-0600 file")
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Operator policy exceeds64KiB")
    return OperatorPolicy.model_validate_json(raw)


def approval_inputs(policy: SchedulePolicy) -> dict:
    """Bind data/target scope independently of scheduling and one-shot approvals."""
    value = {"operation": policy.operation.split("_", 1)[0], "storage_path": policy.storage_path}
    for name in ["retention", "reconcile", "backup"]:
        item = getattr(policy, name)
        if item is not None:
            value[name] = json.loads(item.model_dump_json())
    if "backup" in value:
        # Preserve existing approvals byte-for-byte when no derived image is
        # selected. The omission retains only the legacy exact official pin.
        if value["backup"].get("postgres_image_id") is None:
            value["backup"].pop("postgres_image_id", None)
        # These remain mandatory current assertions at execution, not evidence
        # that could establish a permanent external-writer/ingress freeze.
        value["backup"].pop("external_writers_paused")
        value["backup"].pop("ingress_maintenance_confirmed")
        value["backup"].pop("validate_resumed_ingestion")
    return value
