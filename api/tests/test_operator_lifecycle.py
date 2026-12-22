import json
import os
import uuid
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.maintenance import backup, backup_io, lifecycle, operations, reconcile_artifacts
from app.maintenance.lifecycle_policy import OperatorPolicy, SchedulePolicy, approval_inputs, canonical, load_policy
from app.maintenance.lifecycle_service import MaintenanceError
from pydantic import ValidationError


def policy(**changes):
    value = {
        "id": str(uuid.uuid4()),
        "label": "Synthetic plan",
        "operation": "retention_plan",
        "retention": {"all_projects": True},
    }
    value.update(changes)
    return SchedulePolicy.model_validate_json(canonical(value))


@pytest.mark.parametrize(
    "changes",
    [
        {"command": "id"},
        {"interval_seconds": 1},
        {"timeout_seconds": 7201},
        {"operation": "retention_apply", "enabled": True},
        {"operation": "retention_apply", "enabled": True, "allow_destructive": True},
        {"retention": {"all_projects": False}},
        {"retention": {"all_projects": True, "project_id": str(uuid.uuid4())}},
        {"reconcile": {"min_age_hours": float("inf")}},
    ],
)
def test_policy_rejects_unbounded_or_implicit_execution(changes):
    with pytest.raises((ValidationError, ValueError)):
        policy(**changes)


def test_approval_scope_ignores_only_scheduler_fields():
    original = policy()
    value = original.public_dict()
    value.update(
        operation="retention_apply",
        enabled=True,
        allow_destructive=True,
        plan_id=str(uuid.uuid4()),
        interval_seconds=1800,
    )
    candidate = SchedulePolicy.model_validate_json(canonical(value))
    assert approval_inputs(original) == approval_inputs(candidate)
    value["retention"]["max_delete"] += 1
    assert approval_inputs(original) != approval_inputs(SchedulePolicy.model_validate_json(canonical(value)))


def test_policy_file_private_regular_bounded_and_unique(tmp_path):
    path = tmp_path / "policy.json"
    value = {"schedules": [policy().public_dict()]}
    path.write_bytes(canonical(value))
    path.chmod(0o600)
    assert len(load_policy(path).schedules) == 1
    path.chmod(0o644)
    with pytest.raises(ValueError):
        load_policy(path)
    path.chmod(0o600)
    link = tmp_path / "link"
    link.symlink_to(path)
    with pytest.raises(OSError):
        load_policy(link)
    value["schedules"] *= 2
    with pytest.raises(ValidationError):
        OperatorPolicy.model_validate_json(canonical(value))
    path.write_bytes(b" " * 65537)
    with pytest.raises(ValueError, match="64KiB"):
        load_policy(path)


def test_copy_roundtrip_hashes_and_rejects_existing_target(tmp_path):
    source, snapshot, restored = [tmp_path / name for name in ["source", "snapshot", "restored"]]
    (source / "nested").mkdir(parents=True)
    (source / "nested" / "file").write_bytes(b"synthetic\x00data")
    (source / "empty").mkdir()
    restored.mkdir()
    manifest = backup_io.snapshot(source, snapshot, max_files=10, max_bytes=1024)
    assert backup_io.validate(snapshot, manifest, max_files=10, max_bytes=1024) == 14
    backup_io.restore(snapshot, restored, manifest, max_files=10, max_bytes=1024)
    assert (restored / "nested/file").read_bytes() == b"synthetic\x00data"
    with pytest.raises(ValueError, match="empty target"):
        backup_io.restore(snapshot, restored, manifest, max_files=10, max_bytes=1024)


@pytest.mark.parametrize("kind", ["symlink", "fifo", "files", "bytes"])
def test_copy_rejects_links_special_files_and_limits(tmp_path, kind):
    source = tmp_path / "source"
    source.mkdir()
    if kind == "symlink":
        (source / "x").symlink_to(tmp_path)
    elif kind == "fifo":
        os.mkfifo(source / "x")
    else:
        (source / "x").write_bytes(b"123")
    with pytest.raises(ValueError):
        backup_io.snapshot(
            source, tmp_path / "target", max_files=0 if kind == "files" else 10, max_bytes=2 if kind == "bytes" else 10
        )


@pytest.mark.parametrize("mutation", ["traversal", "duplicate", "link_parent", "hash", "unlisted", "mode", "size"])
def test_restore_rejects_malicious_or_changed_backups(tmp_path, mutation):
    source, snapshot = tmp_path / "source", tmp_path / "snapshot"
    (source / "nested").mkdir(parents=True)
    (source / "nested/file").write_bytes(b"fixture")
    manifest = backup_io.snapshot(source, snapshot, max_files=10, max_bytes=100)
    if mutation == "traversal":
        manifest["entries"][-1]["key"] = "../outside"
    elif mutation == "duplicate":
        manifest["entries"].append(deepcopy(manifest["entries"][-1]))
    elif mutation == "link_parent":
        (snapshot / "nested/file").unlink()
        (snapshot / "nested").rmdir()
        (snapshot / "nested").symlink_to(source / "nested")
    elif mutation == "hash":
        (snapshot / "nested/file").write_bytes(b"changed")
    elif mutation == "unlisted":
        (snapshot / "extra").write_bytes(b"x")
    elif mutation == "mode":
        manifest["entries"][-1]["mode"] = 0o4777
    elif mutation == "size":
        manifest["bytes"] += 1
    with pytest.raises((ValueError, OSError)):
        backup_io.validate(snapshot, manifest, max_files=10, max_bytes=100)


def test_reconcile_scan_has_explicit_entry_limit(tmp_path):
    for index in range(3):
        (tmp_path / str(index)).write_bytes(b"x")
    with pytest.raises(ValueError, match="entry limit"):
        reconcile_artifacts.scan_candidates(tmp_path, set(), cutoff=datetime.now(UTC), max_entries=2)


def test_retention_uses_existing_guarded_entrypoint():
    value = policy(operation="retention_apply", allow_destructive=True)
    with pytest.raises(MaintenanceError):
        operations.retention_arguments(value, None)
    arguments = operations.retention_arguments(value, {"sha256": "a" * 64})
    assert "--all-projects" in arguments
    assert arguments[-4:] == ["--confirm", "DELETE-ELIGIBLE-RUNS", "--reviewed-plan-sha256", "a" * 64]


def test_reconciliation_apply_rejects_changed_approval_before_database(tmp_path):
    value = policy(
        operation="reconcile_apply", retention=None, reconcile={}, allow_destructive=True, storage_path=str(tmp_path)
    )
    with pytest.raises(MaintenanceError, match="RECONCILIATION_PLAN_CHANGED"):
        operations.reconciliation_apply(value, {"sha256": "0" * 64, "details": {"candidates": []}})


def test_maintenance_probe_requires_current_assertions_and_checks_all_paths(monkeypatch):
    options = SimpleNamespace(
        external_writers_paused=False,
        ingress_maintenance_confirmed=True,
        maintenance_base_url="http://127.0.0.1:8080",
        expected_host="test.example",
    )
    with pytest.raises(MaintenanceError):
        backup.probe_maintenance(options)
    options.external_writers_paused = True
    seen = []

    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, method, path, headers):
            seen.append((method, path, headers["Host"]))

        def getresponse(self):
            return SimpleNamespace(status=503)

        def close(self):
            pass

    monkeypatch.setattr(backup.http.client, "HTTPConnection", Connection)
    backup.probe_maintenance(options)
    assert [row[1] for row in seen] == ["/", "/api/health", "/api/projects"]
    options.maintenance_base_url = "http://user:password@localhost/"
    with pytest.raises(MaintenanceError):
        backup.probe_maintenance(options)


def test_cleanup_refuses_resource_with_different_owner(monkeypatch):
    monkeypatch.setattr(backup, "docker", lambda args, **kwargs: b"owned-name\n")
    monkeypatch.setattr(backup, "_inspect", lambda *args: {"Config": {"Labels": {backup.LABEL: "other"}}})
    with pytest.raises(MaintenanceError, match="OWNERSHIP_MISMATCH"):
        backup.cleanup_validation({"token": "test", "container": ["owned-name"]})


def test_cleanup_discovers_create_acknowledgement_lost_resources(monkeypatch):
    removed = []

    def command(arguments, **kwargs):
        if arguments[0] == "container" and "--filter" in arguments:
            return b"lost-ack-container\n"
        if arguments[:2] == ["container", "ls"]:
            return b"lost-ack-container\n"
        if "rm" in arguments:
            removed.append(arguments)
        return b""

    monkeypatch.setattr(backup, "docker", command)
    monkeypatch.setattr(backup, "_inspect", lambda *args: {"Config": {"Labels": {backup.LABEL: "test"}}})
    backup.cleanup_validation({"token": "test", "container": [], "network": [], "volume": []})
    assert removed == [["container", "rm", "--force", "lost-ack-container"]]


def test_restore_requires_independently_retained_manifest_hash_before_docker(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    identifier = uuid.uuid4()
    folder = tmp_path / str(identifier)
    folder.mkdir(mode=0o700)
    (folder / "manifest.json").write_bytes(b"{}")
    value = policy(
        operation="restore_validate",
        retention=None,
        backup_id=str(identifier),
        backup_manifest_sha256="0" * 64,
        backup={
            "compose_project": "synthetic",
            "compose_file": "/unused",
            "env_file": "/unused",
            "backup_root": str(tmp_path),
            "maintenance_base_url": "http://localhost",
            "expected_host": "test.example",
        },
    )
    monkeypatch.setattr(
        backup, "docker", lambda *args, **kwargs: pytest.fail("Docker must not run for a changed manifest")
    )
    with pytest.raises(MaintenanceError, match="FINGERPRINT_MISMATCH"):
        backup.restore_validate(value, uuid.uuid4())


@pytest.mark.parametrize("replaced", [None, "db", "gateway", "bootstrap"])
def test_resume_checks_entire_saved_set_and_never_starts_previously_stopped_bootstrap(tmp_path, monkeypatch, replaced):
    value = policy(
        operation="backup",
        retention=None,
        backup={
            "compose_project": "synthetic",
            "compose_file": "/unused",
            "env_file": "/unused",
            "backup_root": str(tmp_path),
            "maintenance_base_url": "http://localhost",
            "expected_host": "test.example",
        },
    )
    tmp_path.chmod(0o700)
    run_id = uuid.uuid4()
    folder = tmp_path / str(run_id)
    folder.mkdir()
    containers = [
        {"service": name, "id": name, "image_id": "image", "running": running}
        for name, running in [("bootstrap", False), ("api", True), ("redis", True), ("db", True), ("gateway", True)]
    ]
    details = {"plan_sha256": "a" * 64, "containers": containers}
    (folder / "source-state.json").write_text(
        json.dumps({"plan_sha256": "a" * 64, "project": "synthetic", "prior_containers": containers})
    )
    monkeypatch.setattr(backup, "probe_maintenance", lambda options: None)
    monkeypatch.setattr(
        backup,
        "_inspect",
        lambda kind, name: {
            "Id": name,
            "Image": "changed" if name == replaced else "image",
            "State": {"Running": False},
            "Config": {"Labels": {"com.docker.compose.project": "synthetic", "com.docker.compose.service": name}},
        },
    )
    calls = []
    monkeypatch.setattr(backup, "docker", lambda args, **kwargs: calls.append(args))
    if replaced:
        with pytest.raises(MaintenanceError, match="BACKUP_SOURCE_CONTAINER_CHANGED"):
            backup.resume_source(value, details, run_id, "a" * 64)
        assert not calls
        return
    result = backup.resume_source(value, details, run_id, "a" * 64)
    assert calls == [["start", "redis"], ["start", "api"]]
    assert "bootstrap" not in result["resumed_services"]


def test_restore_and_copy_resource_limits_are_bounded_and_bound_to_approval():
    value = policy(
        operation="backup",
        retention=None,
        backup={
            "compose_project": "synthetic",
            "compose_file": "/unused",
            "env_file": "/unused",
            "backup_root": "/unused",
            "maintenance_base_url": "http://localhost",
            "expected_host": "test.example",
        },
    )
    for kind, memory in (("postgres", "2048m"), ("redis", "512m"), ("copy", "512m")):
        args = backup._validation_limits(value, kind)
        assert args == ["--memory", memory, "--memory-swap", memory, "--cpus", "2", "--pids-limit", "256"]
    changed = value.public_dict()
    changed["backup"]["restore_postgres_memory_mib"] = 4096
    assert approval_inputs(value) != approval_inputs(SchedulePolicy.model_validate_json(canonical(changed)))
    changed["backup"]["validation_cpus"] = 100
    with pytest.raises(ValidationError):
        SchedulePolicy.model_validate_json(canonical(changed))


def test_interruption_handler_raises_for_child_cleanup():
    with pytest.raises(KeyboardInterrupt):
        lifecycle.interrupt_handler(None, None)


def test_child_deadline_terminates_process_group(tmp_path, monkeypatch):
    import subprocess
    import sys

    original = subprocess.Popen
    created = []

    def controlled(arguments, **kwargs):
        assert arguments == [sys.executable, "-m", "app.maintenance.operations"]
        child = original([sys.executable, "-c", "import time; time.sleep(20)"], **kwargs)
        created.append(child)
        return child

    monkeypatch.setattr(lifecycle.subprocess, "Popen", controlled)
    value = policy()
    # Shorten a validated policy only inside this test; public inputs require30s.
    value.timeout_seconds = 0
    with pytest.raises(MaintenanceError, match="DEADLINE_EXCEEDED"):
        lifecycle.child_operation(value, None, uuid.uuid4())
    assert created and created[0].poll() is not None


def test_backup_failure_after_stops_preserves_recovery_state_without_restart(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    compose, env = tmp_path / "compose.yml", tmp_path / "source.env"
    compose.write_bytes(b"services: {}\n")
    env.write_bytes(b"SYNTHETIC=true\n")
    options = {
        "compose_project": "synthetic",
        "compose_file": str(compose),
        "env_file": str(env),
        "backup_root": str(tmp_path),
        "maintenance_base_url": "http://localhost",
        "expected_host": "test.example",
    }
    value = policy(operation="backup", retention=None, backup=options)
    containers = [
        {"service": name, "id": name, "image_id": "image", "running": name != "bootstrap"}
        for name in ["api", "worker", "bootstrap", "db", "redis", "gateway"]
    ]
    details = {
        "plan_sha256": "a" * 64,
        "project": "synthetic",
        "containers": containers,
        "configuration_sha256": {
            "compose": backup.backup_io.digest(compose)[0],
            "environment": backup.backup_io.digest(env)[0],
        },
        "volumes": {"artifacts": "artifacts", "redis": "redis"},
    }
    monkeypatch.setattr(backup, "capture_plan", lambda policy: details)
    monkeypatch.setattr(backup, "probe_maintenance", lambda options: None)
    calls = []

    def command(arguments, **kwargs):
        calls.append(arguments)
        return b"0" if arguments[-1] == "DBSIZE" else b"OK" if arguments[-1] == "SAVE" else b""

    monkeypatch.setattr(backup, "docker", command)

    def storage_failure(*args, **kwargs):
        raise MaintenanceError("SYNTHETIC_STORAGE_FAILURE")

    monkeypatch.setattr(backup, "redis_queue_state", lambda identifier: {})
    monkeypatch.setattr(backup, "_copy_volume", storage_failure)
    identifier = uuid.uuid4()
    with pytest.raises(MaintenanceError, match="SYNTHETIC_STORAGE_FAILURE"):
        backup.cold_backup(value, {"sha256": "a" * 64, "details": details}, identifier)
    state = json.loads((tmp_path / str(identifier) / "source-state.json").read_bytes())
    assert state["phase"] == "writers_and_redis_stopped" and not state["resumed"]
    assert not (tmp_path / str(identifier) / "manifest.json").exists()
    assert [arguments[-1] for arguments in calls if arguments[0] == "stop"] == ["api", "worker", "bootstrap", "redis"]
    assert not any(arguments[0] == "start" for arguments in calls)


def test_approved_backup_database_images_track_compose_pins():
    root = Path(__file__).parents[2]
    compose = (root / "docker-compose.yml").read_text()
    postgres = (root / "deploy/postgres/Dockerfile").read_text()
    assert "share-sentinel-postgres:19.0-local1" in compose
    assert f"FROM {backup.PG_BASE_IMAGE}" in postgres.splitlines()
    assert f'LABEL {backup.PG_BASE_LABEL}="{backup.PG_BASE_IMAGE}"' in postgres.splitlines()
    assert backup.REDIS_IMAGE in compose


def backup_policy(**options):
    return policy(
        operation="backup",
        retention=None,
        backup={
            "compose_project": "synthetic",
            "compose_file": "/unused",
            "env_file": "/unused",
            "backup_root": "/unused",
            "maintenance_base_url": "http://localhost",
            "expected_host": "test.example",
            **options,
        },
    )


@pytest.mark.parametrize("image", ["share-sentinel-postgres:19.0-local1", "sha256:abc", "a" * 64, "sha256:" + "A" * 64])
def test_backup_policy_rejects_nonexact_postgres_images(image):
    with pytest.raises(ValidationError):
        backup_policy(postgres_image_id=image)


def test_absent_postgres_image_keeps_legacy_scope_and_public_policy():
    value = backup_policy()
    legacy = json.loads(value.backup.model_dump_json())
    legacy.pop("postgres_image_id")
    expected = deepcopy(legacy)
    for key in ["external_writers_paused", "ingress_maintenance_confirmed", "validate_resumed_ingestion"]:
        expected.pop(key)
    assert approval_inputs(value) == {"operation": "backup", "storage_path": "/artifacts", "backup": expected}
    assert value.public_dict()["backup"] == legacy
    changed = backup_policy(postgres_image_id="sha256:" + "a" * 64)
    assert approval_inputs(changed) != approval_inputs(value)
    assert backup._postgres_binding(value.backup) == {"postgres_image": backup.PG_IMAGE}


@pytest.mark.parametrize("wrong", [None, "id", "base", "missing_label"])
def test_local_postgres_requires_operator_exact_id_and_matching_base_label(monkeypatch, wrong):
    identifier = "sha256:" + "a" * 64
    value = backup_policy(postgres_image_id=identifier)
    calls = []

    def inspect(kind, reference):
        calls.append((kind, reference))
        return {
            "Id": "sha256:" + "b" * 64 if wrong == "id" else identifier,
            "Config": {
                "Labels": {}
                if wrong == "missing_label"
                else {backup.PG_BASE_LABEL: backup.PG_IMAGE if wrong == "base" else backup.PG_BASE_IMAGE}
            },
        }

    monkeypatch.setattr(backup, "_inspect", inspect)
    if wrong:
        with pytest.raises(MaintenanceError, match="DATABASE_IMAGE_NOT_APPROVED"):
            backup._checked_postgres_image(value.backup)
    else:
        assert backup._checked_postgres_image(value.backup) == identifier
    assert calls == [("image", identifier)]


@pytest.mark.parametrize("wrong", [None, "postgres_image", "postgres_image_id", "postgres_base_image"])
def test_local_postgres_manifest_binds_id_base_and_policy(wrong):
    value = backup_policy(postgres_image_id="sha256:" + "a" * 64)
    manifest = backup._postgres_binding(value.backup)
    if wrong:
        manifest[wrong] = "sha256:" + "b" * 64
        with pytest.raises(MaintenanceError, match="MANIFEST_CONTRACT_MISMATCH"):
            backup._check_postgres_manifest(value.backup, manifest)
    else:
        backup._check_postgres_manifest(value.backup, manifest)
    with pytest.raises(MaintenanceError, match="MANIFEST_CONTRACT_MISMATCH"):
        backup._check_postgres_manifest(backup_policy().backup, manifest)


@pytest.mark.parametrize("local", [False, True])
def test_restore_legacy_and_local_postgres_use_verified_id_without_pull(tmp_path, monkeypatch, local):
    tmp_path.chmod(0o700)
    identifier = "sha256:" + "a" * 64
    options = {"backup_root": str(tmp_path), **({"postgres_image_id": identifier} if local else {})}
    value = backup_policy(**options)
    backup_id = uuid.uuid4()
    folder = tmp_path / str(backup_id)
    folder.mkdir(mode=0o700)
    (folder / "configuration").mkdir(mode=0o700)
    names = [
        "database.dump",
        "artifacts.json",
        "redis.json",
        "configuration/compose.yml",
        "configuration/deployment.env",
    ]
    for name in names:
        (folder / name).write_bytes(b"{}")
    manifest = {
        "version": 1,
        "backup_id": str(backup_id),
        **backup._postgres_binding(value.backup),
        "redis_image": backup.REDIS_IMAGE,
        "database": {"user": "review", "database": "review"},
        "files": {name: {"sha256": backup_io.digest(folder / name)[0], "size": 2} for name in names},
    }
    (folder / "manifest.json").write_bytes(canonical(manifest))
    raw = value.public_dict()
    raw.update(
        operation="restore_validate",
        backup_id=str(backup_id),
        backup_manifest_sha256=backup_io.digest(folder / "manifest.json")[0],
    )
    value = SchedulePolicy.model_validate_json(canonical(raw))
    inspected, started = [], []

    def inspect(kind, reference):
        inspected.append((kind, reference))
        return {"Id": identifier, "Config": {"Labels": {backup.PG_BASE_LABEL: backup.PG_BASE_IMAGE}}}

    def command(arguments, **kwargs):
        if arguments[:2] == ["network", "create"]:
            return b"owned-network"
        if arguments[:2] == ["volume", "create"]:
            return b"owned-volume"
        started.append(arguments)
        raise MaintenanceError("SYNTHETIC_BEFORE_CONTAINER_START")

    monkeypatch.setattr(backup, "_inspect", inspect)
    monkeypatch.setattr(backup, "docker", command)
    monkeypatch.setattr(backup.backup_io, "validate", lambda *args, **kwargs: 0)
    monkeypatch.setattr(backup, "_copy_volume", lambda *args: None)
    monkeypatch.setattr(backup, "cleanup_validation", lambda *args: None)
    with pytest.raises(MaintenanceError, match="SYNTHETIC_BEFORE_CONTAINER_START"):
        backup.restore_validate(value, uuid.uuid4())
    assert inspected == [("image", identifier if local else backup.PG_IMAGE)]
    assert len(started) == 1 and started[0][-1] == identifier
    assert started[0][started[0].index("--pull") + 1] == "never"


def test_redis_queue_state_preserves_pel_but_ignores_elapsed_metrics(monkeypatch):
    idle, deliveries = 10, 2

    def redis_json(identifier, *arguments):
        if arguments[0] == "EXISTS":
            return 1
        if arguments[:2] == ("XINFO", "STREAM"):
            return {
                "length": 1,
                "last-generated-id": "1-0",
                "max-deleted-entry-id": "0-0",
                "entries-added": 1,
                "recorded-first-entry-id": "1-0",
                "groups": 1,
                "first-entry": ["1-0", ["run_id", "synthetic"]],
                "last-entry": ["1-0", ["run_id", "synthetic"]],
            }
        if arguments[:2] == ("XINFO", "GROUPS"):
            return [{"name": "ingest_workers", "pending": 1, "last-delivered-id": "1-0", "entries-read": 1}]
        if arguments[:2] == ("XINFO", "CONSUMERS"):
            return [{"name": "fixture", "pending": 1, "idle": idle, "inactive": idle + 1}]
        if arguments[0] == "XPENDING":
            return [["1-0", "fixture", idle, deliveries]]
        pytest.fail(str(arguments))

    monkeypatch.setattr(backup, "_redis_json", redis_json)
    first = backup.redis_queue_state("source")
    idle = 20000
    assert first == backup.redis_queue_state("restored")
    deliveries = 3
    assert first != backup.redis_queue_state("changed")


def test_redis_queue_pending_cap_fails_without_partial_claim(monkeypatch):
    def redis_json(identifier, *arguments):
        if arguments[0] == "EXISTS":
            return 1
        if arguments[:2] == ("XINFO", "STREAM"):
            return {
                "length": 1001,
                "last-generated-id": "1001-0",
                "max-deleted-entry-id": "0-0",
                "entries-added": 1001,
                "recorded-first-entry-id": "1-0",
                "groups": 1,
            }
        if arguments[:2] == ("XINFO", "GROUPS"):
            return [{"name": "ingest_workers", "pending": 1001}]
        pytest.fail("Truncated pending work must not be presented as verified")

    monkeypatch.setattr(backup, "_redis_json", redis_json)
    with pytest.raises(MaintenanceError, match="QUEUE_PENDING_LIMIT"):
        backup.redis_queue_state("source")


def test_restore_waits_for_tcp_server_before_sql_not_temporary_initdb_socket(monkeypatch):
    attempts, queries = [], []

    def command(arguments, **kwargs):
        assert arguments[2:6] == ["pg_isready", "-h", "127.0.0.1", "-t"]
        attempts.append(arguments)
        if len(attempts) < 3:
            raise MaintenanceError("SYNTHETIC_TEMPORARY_INITDB_SERVER")
        return b"accepting connections"

    monkeypatch.setattr(backup, "docker", command)
    monkeypatch.setattr(backup, "_psql", lambda *arguments: queries.append(arguments) or "1")
    monkeypatch.setattr(backup.time, "sleep", lambda seconds: None)
    backup.wait_postgres("synthetic", "postgres", "review")
    assert len(attempts) == 3 and len(queries) == 1
