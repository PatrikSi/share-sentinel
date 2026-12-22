"""Local cold backup and disposable restore rehearsal, never an HTTP endpoint.

Docker administration is required on the operator host. All Docker operations
use fixed argv, exact container IDs and project/ownership labels. There is no
automatic source restart after a successful or failed backup.
"""

import hashlib
import http.client
import json
import os
import re
import stat
import subprocess
import tempfile
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
from psycopg import sql

from app.maintenance import backup_io
from app.maintenance.lifecycle_policy import SchedulePolicy, approval_inputs, canonical, fingerprint
from app.maintenance.lifecycle_service import MaintenanceError

PYTHON_IMAGE = "python:3.15.3-slim@sha256:614f36057c9e5cc2d5e0f537d9e6986170e27bc010d05aefe969ab3e11da9f5f"
PG_IMAGE = "postgres:19.0@sha256:f8f9045d6c44914ba11f543c384de341695e210d2af440c6b82a409de20a80c6"
PG_BASE_IMAGE = "postgres:19.0@sha256:a3b48114862b375a73475637947e96ac529f8833eb805f85e9b3c7257e5f03e8"
PG_BASE_LABEL = "io.share-sentinel.postgres-base"
REDIS_IMAGE = "redis:8.12.2@sha256:f0f308ce3b9a22a57e11df9e8d7fdfc48daf4351c3ca3d2c017a2fb0e9df071a"
WRITERS = {"api", "worker", "bootstrap", "notifications"}
ALLOWED_SERVICES = WRITERS | {"db", "redis", "gateway", "ui", "collector"}
LABEL = "io.share-sentinel.restore-validation"
JSON_LIMIT = 16777216
REDIS_QUEUE_STATE_LIMIT = 262144


def _read(path: Path, limit=JSON_LIMIT):
    if path.resolve() != path.absolute():
        raise MaintenanceError("BACKUP_METADATA_LINK_REJECTED")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise MaintenanceError("BACKUP_METADATA_LIMIT")
        return stream.read(limit + 1)


def _directory(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute() or path.resolve() != path:
        raise MaintenanceError("BACKUP_PATH_MUST_BE_ABSOLUTE_WITHOUT_LINKS")
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(descriptor)
        if info.st_uid not in {0, os.geteuid()} or info.st_mode & 0o077:
            raise MaintenanceError("BACKUP_ROOT_REQUIRES_PRIVATE_TRUSTED_OWNER")
    finally:
        os.close(descriptor)
    return path


def _write(path: Path, value: dict):
    raw = canonical(value)
    if len(raw) > JSON_LIMIT:
        raise MaintenanceError("BACKUP_METADATA_LIMIT")
    temporary = path.with_name(path.name + ".new")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def docker(arguments, *, timeout=60, input_bytes=None, output_path=None, max_bytes=JSON_LIMIT):
    """Private bounded stdout/stderr. Docker errors never return secrets to callers."""
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        os.fchmod(output.fileno(), 0o600)
        os.fchmod(errors.fileno(), 0o600)
        process = subprocess.Popen(
            ["docker", *arguments],
            stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
            stdout=output,
            stderr=errors,
            shell=False,
        )
        try:
            if input_bytes is not None:
                process.stdin.write(input_bytes)
                process.stdin.close()
            end = time.monotonic() + timeout
            while process.poll() is None:
                if (
                    time.monotonic() >= end
                    or max(os.fstat(output.fileno()).st_size, os.fstat(errors.fileno()).st_size) > max_bytes
                ):
                    raise MaintenanceError("BACKUP_DOCKER_DEADLINE_OR_OUTPUT_LIMIT")
                time.sleep(0.05)
            if process.returncode:
                raise MaintenanceError("BACKUP_DOCKER_OPERATION_FAILED")
            if max(os.fstat(output.fileno()).st_size, os.fstat(errors.fileno()).st_size) > max_bytes:
                raise MaintenanceError("BACKUP_DOCKER_OUTPUT_LIMIT")
            output.seek(0)
            if output_path:
                descriptor = os.open(output_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(descriptor, "wb") as destination:
                    for chunk in iter(lambda: output.read(1048576), b""):
                        destination.write(chunk)
                    destination.flush()
                    os.fsync(destination.fileno())
                return None
            value = output.read(max_bytes + 1)
            if len(value) > max_bytes:
                raise MaintenanceError("BACKUP_DOCKER_OUTPUT_LIMIT")
            return value
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def _inspect(kind, identifier):
    return json.loads(docker([kind, "inspect", identifier]))[0]


def _postgres_binding(options):
    if options.postgres_image_id is None:
        return {"postgres_image": PG_IMAGE}
    return {
        "postgres_image": options.postgres_image_id,
        "postgres_image_id": options.postgres_image_id,
        "postgres_base_image": PG_BASE_IMAGE,
    }


def _checked_postgres_image(options):
    reference = options.postgres_image_id or PG_IMAGE
    image = _inspect("image", reference)
    identifier = image.get("Id", "")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", identifier):
        raise MaintenanceError("BACKUP_DATABASE_IMAGE_NOT_APPROVED")
    if options.postgres_image_id is not None and (
        identifier != options.postgres_image_id
        or (image.get("Config", {}).get("Labels") or {}).get(PG_BASE_LABEL) != PG_BASE_IMAGE
    ):
        raise MaintenanceError("BACKUP_DATABASE_IMAGE_NOT_APPROVED")
    return identifier


def _check_postgres_manifest(options, manifest):
    expected = _postgres_binding(options)
    if any(manifest.get(key) != value for key, value in expected.items()) or (
        options.postgres_image_id is None
        and any(key in manifest for key in ("postgres_image_id", "postgres_base_image"))
    ):
        raise MaintenanceError("RESTORE_MANIFEST_CONTRACT_MISMATCH")


def _pg_parameters(container):
    env = dict(item.split("=", 1) for item in container["Config"].get("Env", []) if "=" in item)
    user, database = env.get("POSTGRES_USER", "postgres"), env.get("POSTGRES_DB", env.get("POSTGRES_USER", "postgres"))
    if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", value) for value in [user, database]):
        raise MaintenanceError("BACKUP_DATABASE_NAME_UNSUPPORTED")
    return user, database


def _psql(identifier, user, database, query):
    raw = docker(
        ["exec", "-i", identifier, "psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-U", user, "-d", database],
        input_bytes=query.encode(),
        timeout=120,
    )
    return raw.decode().strip()


def wait_postgres(identifier, user, database):
    # Official initdb temporarily accepts UNIX-socket connections before its
    # final server starts. That temporary server explicitly disables TCP.
    end = time.monotonic() + 60
    while True:
        try:
            docker(
                ["exec", identifier, "pg_isready", "-h", "127.0.0.1", "-t", "2", "-U", user, "-d", database], timeout=5
            )
            if _psql(identifier, user, database, "SELECT 1;") == "1":
                return
        except MaintenanceError:
            if time.monotonic() >= end:
                raise MaintenanceError("RESTORE_DATABASE_NOT_READY")
        if time.monotonic() >= end:
            raise MaintenanceError("RESTORE_DATABASE_NOT_READY")
        time.sleep(0.5)


def _redis_json(identifier, *arguments):
    return json.loads(
        docker(["exec", identifier, "redis-cli", "--json", *arguments], max_bytes=REDIS_QUEUE_STATE_LIMIT)
    )


def _redis_mapping(value):
    if isinstance(value, dict):
        return value
    if (
        not isinstance(value, list)
        or len(value) % 2
        or any(not isinstance(value[index], str) for index in range(0, len(value), 2))
    ):
        raise MaintenanceError("BACKUP_REDIS_QUEUE_PROTOCOL_INVALID")
    return dict(zip(value[::2], value[1::2], strict=True))


def redis_queue_state(identifier):
    """Bounded semantic check of the application's durable stream and PEL.

    Idle/inactive times necessarily advance. Expiring rate-limit/session keys
    are not durable jobs. File hashes cover the complete persistence files;
    this is a stream-boundary/group/PEL check, not an all-entry semantic scan.
    """
    key = "ingest_jobs"
    if _redis_json(identifier, "EXISTS", key) == 0:
        return {key: {"exists": False}}
    info = _redis_mapping(_redis_json(identifier, "XINFO", "STREAM", key))
    fields = [
        "length",
        "last-generated-id",
        "max-deleted-entry-id",
        "entries-added",
        "recorded-first-entry-id",
        "groups",
    ]
    if any(field not in info for field in fields):
        raise MaintenanceError("BACKUP_REDIS_QUEUE_PROTOCOL_INVALID")
    stream = {field: info[field] for field in fields}
    stream["boundary_entries_sha256"] = fingerprint({"first": info.get("first-entry"), "last": info.get("last-entry")})
    groups = _redis_json(identifier, "XINFO", "GROUPS", key)
    if not isinstance(groups, list) or len(groups) > 50:
        raise MaintenanceError("BACKUP_REDIS_QUEUE_GROUP_LIMIT")
    normalized, total_pending, total_consumers = [], 0, 0
    for raw_group in groups:
        group = _redis_mapping(raw_group)
        name = group["name"]
        if not isinstance(name, str) or not name or len(name.encode()) > 256 or name.startswith("-"):
            raise MaintenanceError("BACKUP_REDIS_QUEUE_GROUP_INVALID")
        pending_count = group["pending"]
        if not isinstance(pending_count, int) or pending_count < 0:
            raise MaintenanceError("BACKUP_REDIS_QUEUE_PROTOCOL_INVALID")
        total_pending += pending_count
        if total_pending > 1000:
            raise MaintenanceError("BACKUP_REDIS_QUEUE_PENDING_LIMIT")
        pending = _redis_json(identifier, "XPENDING", key, name, "-", "+", "1001")
        if not isinstance(pending, list) or len(pending) != pending_count:
            raise MaintenanceError("BACKUP_REDIS_QUEUE_PENDING_CHANGED_OR_TRUNCATED")
        pel = []
        for item in pending:
            if not isinstance(item, list) or len(item) != 4:
                raise MaintenanceError("BACKUP_REDIS_QUEUE_PROTOCOL_INVALID")
            # [message ID, consumer name, elapsed idle ms, delivery count].
            pel.append({"id": item[0], "consumer": item[1], "deliveries": item[3]})
        consumers = _redis_json(identifier, "XINFO", "CONSUMERS", key, name)
        if not isinstance(consumers, list):
            raise MaintenanceError("BACKUP_REDIS_QUEUE_PROTOCOL_INVALID")
        total_consumers += len(consumers)
        if total_consumers > 1000:
            raise MaintenanceError("BACKUP_REDIS_QUEUE_CONSUMER_LIMIT")
        stable_consumers = []
        for consumer in consumers:
            value = _redis_mapping(consumer)
            stable_consumers.append({"name": value["name"], "pending": value["pending"]})
        normalized.append(
            {
                "name": name,
                "last-delivered-id": group["last-delivered-id"],
                "entries-read": group.get("entries-read"),
                "pending": pel,
                "consumers": sorted(stable_consumers, key=lambda row: row["name"]),
            }
        )
    result = {key: {"exists": True, "stream": stream, "groups": sorted(normalized, key=lambda row: row["name"])}}
    if len(canonical(result)) > REDIS_QUEUE_STATE_LIMIT:
        raise MaintenanceError("BACKUP_REDIS_QUEUE_METADATA_LIMIT")
    return result


def _volume(container, destination, project):
    matches = [item for item in container["Mounts"] if item["Destination"] == destination]
    if len(matches) != 1 or matches[0]["Type"] != "volume":
        raise MaintenanceError("BACKUP_REQUIRES_COMPOSE_NAMED_VOLUMES")
    name = matches[0]["Name"]
    volume = _inspect("volume", name)
    if volume.get("Labels", {}).get("com.docker.compose.project") != project:
        raise MaintenanceError("BACKUP_VOLUME_PROJECT_MISMATCH")
    return name


def _file_fingerprint(value, *, private=False):
    path = Path(value)
    if not path.is_absolute() or path.resolve() != path:
        raise MaintenanceError("BACKUP_CONFIG_PATH_UNSAFE")
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid not in {0, os.geteuid()}
        or info.st_mode & (0o077 if private else 0o022)
    ):
        raise MaintenanceError("BACKUP_CONFIG_OWNERSHIP_UNSAFE")
    return hashlib.sha256(_read(path, 2097152)).hexdigest()


def capture_plan(policy: SchedulePolicy) -> dict:
    options = policy.backup
    _directory(options.backup_root)
    hashes = {
        "compose": _file_fingerprint(options.compose_file),
        "environment": _file_fingerprint(options.env_file, private=True),
    }
    ids = docker(
        [
            "ps",
            "--all",
            "--filter",
            f"label=com.docker.compose.project={options.compose_project}",
            "--format",
            "{{.ID}}",
        ]
    )
    containers, full = [], {}
    for identifier in ids.decode().split():
        item = _inspect("container", identifier)
        labels = item["Config"].get("Labels", {}) or {}
        service = labels.get("com.docker.compose.service")
        if service not in ALLOWED_SERVICES or labels.get("com.docker.compose.oneoff", "False").lower() == "true":
            raise MaintenanceError("BACKUP_PROJECT_HAS_UNSUPPORTED_CONTAINER")
        if service in full:
            raise MaintenanceError("BACKUP_PROJECT_REPLICAS_UNSUPPORTED")
        if service == "collector" and item["State"]["Running"]:
            raise MaintenanceError("BACKUP_COLLECTOR_MUST_BE_STOPPED")
        full[service] = item
        containers.append(
            {"service": service, "id": item["Id"], "image_id": item["Image"], "running": item["State"]["Running"]}
        )
    if not {"db", "redis", "api", "worker", "bootstrap", "gateway"} <= full.keys():
        raise MaintenanceError("BACKUP_PROJECT_INCOMPLETE")
    if not all(full[name]["State"]["Running"] for name in ["db", "redis", "gateway"]):
        raise MaintenanceError("BACKUP_DEPENDENCY_NOT_RUNNING")
    if full["bootstrap"]["State"]["Running"]:
        raise MaintenanceError("BACKUP_BOOTSTRAP_MUST_HAVE_FINISHED")
    if _checked_postgres_image(options) != full["db"]["Image"]:
        raise MaintenanceError("BACKUP_DATABASE_IMAGE_NOT_APPROVED")
    for name, image in [("redis", REDIS_IMAGE)]:
        if _inspect("image", image)["Id"] != full[name]["Image"]:
            raise MaintenanceError("BACKUP_DATABASE_IMAGE_NOT_APPROVED")
    volumes = {
        "postgres": _volume(full["db"], "/var/lib/postgresql", options.compose_project),
        "redis": _volume(full["redis"], "/data", options.compose_project),
        "artifacts": _volume(full["api"], "/artifacts", options.compose_project),
    }
    user, database = _pg_parameters(full["db"])
    identity = _psql(
        full["db"]["Id"],
        user,
        database,
        "SELECT json_build_object('database',current_database(),'system_identifier',system_identifier::text) FROM pg_control_system();",
    )
    with psycopg.connect(
        os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://", 1), connect_timeout=10
    ) as db:
        connected = db.execute("SELECT current_database(), system_identifier::text FROM pg_control_system()").fetchone()
    identity = json.loads(identity)
    if (identity["database"], identity["system_identifier"]) != connected:
        raise MaintenanceError("BACKUP_CONTROL_DATABASE_IDENTITY_MISMATCH")
    details = {
        "policy": approval_inputs(policy),
        "project": options.compose_project,
        "configuration_sha256": hashes,
        "containers": sorted(containers, key=lambda row: row["service"]),
        "writers": sorted(WRITERS),
        "volumes": volumes,
        "database": {**identity, "user": user},
        **_postgres_binding(options),
        "redis_image": REDIS_IMAGE,
    }
    return {**details, "plan_sha256": fingerprint(details)}


def probe_maintenance(options):
    if not options.external_writers_paused or not options.ingress_maintenance_confirmed:
        raise MaintenanceError("BACKUP_EXTERNAL_MAINTENANCE_ACK_REQUIRED")
    parsed = urlsplit(options.maintenance_base_url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise MaintenanceError("BACKUP_MAINTENANCE_URL_INVALID")
    if any(char in options.expected_host for char in "\r\n/\\"):
        raise MaintenanceError("BACKUP_MAINTENANCE_HOST_INVALID")
    connection_class = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    for path in ["/", "/api/health", "/api/projects"]:
        connection = connection_class(parsed.hostname, parsed.port, timeout=5)
        try:
            connection.request("GET", path, headers={"Host": options.expected_host, "Connection": "close"})
            response = connection.getresponse()
            if response.status != 503:
                raise MaintenanceError("BACKUP_INGRESS_NOT_IN_MAINTENANCE")
        finally:
            connection.close()


def _copy_volume(operation, volume, folder, name, policy):
    helper = Path(backup_io.__file__).resolve()
    mount_folder = str(folder.resolve())
    if any("," in value for value in [volume, mount_folder, str(helper)]):
        raise MaintenanceError("BACKUP_DOCKER_MOUNT_PATH_UNSUPPORTED")
    mounts = [
        "--mount",
        f"type=volume,src={volume},dst=/volume" + (",readonly" if operation == "snapshot" else ""),
        "--mount",
        f"type=bind,src={mount_folder},dst=/backup" + (",readonly" if operation == "restore" else ""),
        "--mount",
        f"type=bind,src={helper},dst=/backup_io.py,readonly",
    ]
    helper_name = "ss-maint-copy-" + uuid.uuid4().hex
    helper_state = folder / (helper_name + ".json")
    token = str(uuid.uuid4())
    _write(helper_state, {"version": 1, "token": token, "container": [helper_name], "volume": [], "network": []})
    arguments = [
        "run",
        "--rm",
        "--name",
        helper_name,
        "--label",
        f"{LABEL}={token}",
        *_validation_limits(policy, "copy"),
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--cap-add",
        "DAC_OVERRIDE",
        "--cap-add",
        "CHOWN",
        "--cap-add",
        "FOWNER",
        "--security-opt",
        "no-new-privileges",
        *mounts,
        PYTHON_IMAGE,
        "python",
        "/backup_io.py",
        operation,
    ]
    if operation == "snapshot":
        arguments += ["/volume", f"/backup/{name}"]
    else:
        arguments += [f"/backup/{name}", "/volume"]
    arguments += [
        f"/backup/{name}.json",
        str(policy.backup.max_files),
        str(policy.backup.max_bytes),
        str(os.geteuid()),
        str(os.getegid()),
    ]
    try:
        docker(arguments, timeout=policy.timeout_seconds)
    finally:
        cleanup_validation({"token": token, "container": [helper_name], "volume": [], "network": []})
        helper_state.unlink()


def _database_state(db, maximum):
    tables = [
        row[0] for row in db.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
    ]
    if len(tables) > 500:
        raise MaintenanceError("BACKUP_TABLE_LIMIT")
    counts = {
        name: db.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier("public", name))).fetchone()[0]
        for name in tables
    }
    sequences = {}
    for (name,) in db.execute("SELECT sequencename FROM pg_sequences WHERE schemaname='public' ORDER BY sequencename"):
        sequences[name] = list(
            db.execute(sql.SQL("SELECT last_value,is_called FROM {}").format(sql.Identifier("public", name))).fetchone()
        )
    references = []
    if "scan_runs" in tables:
        references = [
            dict(zip(["key", "sha256", "size"], row, strict=True))
            for row in db.execute(
                "SELECT artifact_key,artifact_sha256,artifact_size FROM scan_runs WHERE artifact_key IS NOT NULL ORDER BY artifact_key LIMIT %s",
                (maximum + 1,),
            )
        ]
    if (
        len(references) > maximum
        or len(canonical({"references": references, "counts": counts, "sequences": sequences})) > JSON_LIMIT
    ):
        raise MaintenanceError("BACKUP_DATABASE_REFERENCE_LIMIT")
    pending = []
    if "scan_runs" in tables:
        pending = [
            row[0]
            for row in db.execute(
                "SELECT id::text FROM scan_runs WHERE status::text IN ('UPLOADED','INGESTING') ORDER BY id LIMIT 1001"
            )
        ]
        if len(pending) > 1000:
            raise MaintenanceError("BACKUP_PENDING_INGESTION_LIMIT")
    return {"counts": counts, "sequences": sequences, "references": references, "pending_ingestion": pending}


def _check_references(folder, state, manifest):
    entries = {item["key"]: item for item in manifest["entries"] if item["kind"] == "file"}
    for reference in state["references"]:
        backup_io.key(reference["key"])
        item = entries.get(reference["key"])
        if (
            item is None
            or reference["sha256"]
            and item["sha256"] != reference["sha256"]
            or reference["size"] is not None
            and item["size"] != reference["size"]
        ):
            raise MaintenanceError("BACKUP_ARTIFACT_REFERENCE_MISMATCH")


def _backup_folder(policy, identifier):
    return _directory(policy.backup.backup_root) / str(uuid.UUID(str(identifier)))


def cold_backup(policy, plan, run_id):
    if not plan or capture_plan(policy)["plan_sha256"] != plan["sha256"]:
        raise MaintenanceError("BACKUP_DEPLOYMENT_PLAN_CHANGED")
    probe_maintenance(policy.backup)
    details = plan["details"]
    folder = _backup_folder(policy, run_id)
    folder.mkdir(mode=0o700)
    state = {
        "version": 1,
        "run_id": str(run_id),
        "plan_sha256": plan["sha256"],
        "project": details["project"],
        "prior_containers": details["containers"],
        "phase": "prepared",
        "resumed": False,
    }
    _write(folder / "source-state.json", state)  # Durable BEFORE any stop.
    (folder / "configuration").mkdir(mode=0o700)
    for name, source, expected in [
        ("compose.yml", policy.backup.compose_file, details["configuration_sha256"]["compose"]),
        ("deployment.env", policy.backup.env_file, details["configuration_sha256"]["environment"]),
    ]:
        raw = _read(Path(source), 2097152)
        if hashlib.sha256(raw).hexdigest() != expected:
            raise MaintenanceError("BACKUP_CONFIGURATION_CHANGED")
        descriptor = os.open(
            folder / "configuration" / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    started = datetime.now(UTC)
    by_service = {item["service"]: item for item in details["containers"]}
    for item in details["containers"]:
        if item["service"] in WRITERS:
            state.update(phase="quiescing", stop_pending_until=(datetime.now(UTC) + timedelta(seconds=75)).isoformat())
            _write(folder / "source-state.json", state)
            docker(["stop", "--time", "60", item["id"]], timeout=75)
    redis_id, pg_id = by_service["redis"]["id"], by_service["db"]["id"]
    redis_keys = int(docker(["exec", redis_id, "redis-cli", "--raw", "DBSIZE"]).strip())
    queue_state = redis_queue_state(redis_id)
    if docker(["exec", redis_id, "redis-cli", "--raw", "SAVE"]).strip() != b"OK":
        raise MaintenanceError("BACKUP_REDIS_SAVE_FAILED")
    state.update(stop_pending_until=(datetime.now(UTC) + timedelta(seconds=45)).isoformat())
    _write(folder / "source-state.json", state)
    docker(["stop", "--time", "30", redis_id], timeout=45)
    state["phase"] = "writers_and_redis_stopped"
    state.pop("stop_pending_until", None)
    _write(folder / "source-state.json", state)
    _copy_volume("snapshot", details["volumes"]["artifacts"], folder, "artifacts", policy)
    _copy_volume("snapshot", details["volumes"]["redis"], folder, "redis", policy)
    artifacts = json.loads(_read(folder / "artifacts.json"))
    redis = json.loads(_read(folder / "redis.json"))
    used = artifacts["bytes"] + redis["bytes"]
    if used >= policy.backup.max_bytes:
        raise MaintenanceError("BACKUP_TOTAL_BYTE_LIMIT")
    with psycopg.connect(
        os.environ["DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://", 1), connect_timeout=10
    ) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        db.execute("SET LOCAL statement_timeout = '2min'")
        snapshot = db.execute("SELECT pg_export_snapshot()").fetchone()[0]
        snapshot_exported_at = datetime.now(UTC).isoformat()
        database_state = _database_state(db, policy.backup.max_files)
        user, database = details["database"]["user"], details["database"]["database"]
        docker(
            [
                "exec",
                pg_id,
                "pg_dump",
                "-U",
                user,
                "-d",
                database,
                "-Fc",
                "--no-owner",
                "--no-acl",
                "--snapshot",
                snapshot,
            ],
            timeout=policy.timeout_seconds,
            output_path=folder / "database.dump",
            max_bytes=policy.backup.max_bytes - used,
        )
    _check_references(folder, database_state, artifacts)
    manifest = {
        "version": 1,
        "backup_id": str(run_id),
        "plan_sha256": plan["sha256"],
        "project": details["project"],
        "started_at": started.isoformat(),
        "completed_at": datetime.now(UTC).isoformat(),
        "database_snapshot_exported_at": snapshot_exported_at,
        "database": details["database"],
        "database_state": database_state,
        "redis_key_count": redis_keys,
        "redis_queue_state": queue_state,
        "configuration_sha256": details["configuration_sha256"],
        **_postgres_binding(policy.backup),
        "redis_image": REDIS_IMAGE,
        "worker_image_id": by_service["worker"]["image_id"],
        "files": {
            name: {"sha256": backup_io.digest(folder / name)[0], "size": (folder / name).stat().st_size}
            for name in [
                "database.dump",
                "artifacts.json",
                "redis.json",
                "configuration/compose.yml",
                "configuration/deployment.env",
            ]
        },
    }
    bundle_bytes = used + sum(item["size"] for item in manifest["files"].values())
    if bundle_bytes + len(canonical(manifest)) + len(canonical(state)) > policy.backup.max_bytes:
        raise MaintenanceError("BACKUP_TOTAL_BYTE_LIMIT")
    _write(folder / "manifest.json", manifest)
    state["phase"] = "backup_complete_source_held"
    _write(folder / "source-state.json", state)
    return {
        "backup_id": str(run_id),
        "manifest_sha256": backup_io.digest(folder / "manifest.json")[0],
        "artifact_reference_count": len(database_state["references"]),
        "table_count": len(database_state["counts"]),
        "redis_key_count": redis_keys,
        "bytes": bundle_bytes,
        "source_resume_required": True,
        "ingress_maintenance_must_remain": True,
        "database_snapshot_exported_at": snapshot_exported_at,
        "backup_duration_seconds": (datetime.now(UTC) - started).total_seconds(),
    }


def resume_source(policy, details, run_id, confirmation):
    if confirmation != details["plan_sha256"]:
        raise MaintenanceError("BACKUP_PLAN_CONFIRMATION_MISMATCH")
    folder = _backup_folder(policy, run_id)
    state = json.loads(_read(folder / "source-state.json", 1048576))
    if (
        state["plan_sha256"] != confirmation
        or state["project"] != policy.backup.compose_project
        or state["prior_containers"] != details["containers"]
    ):
        raise MaintenanceError("BACKUP_SOURCE_STATE_MISMATCH")
    if state.get("stop_pending_until") and datetime.now(UTC) < datetime.fromisoformat(state["stop_pending_until"]):
        raise MaintenanceError("BACKUP_STOP_MAY_STILL_BE_RUNNING")
    helpers = list(folder.glob("ss-maint-copy-*.json"))
    if len(helpers) > 1000:
        raise MaintenanceError("RESTORE_CLEANUP_RECORD_LIMIT")
    for path in helpers:
        token = str(uuid.UUID(json.loads(_read(path, 1048576))["token"]))
        if docker(["container", "ls", "--all", "--quiet", "--filter", f"label={LABEL}={token}"]).strip():
            raise MaintenanceError("BACKUP_HELPER_CLEANUP_REQUIRED")
    probe_maintenance(policy.backup)
    selected = [
        item
        for item in details["containers"]
        if item["running"] and item["service"] in (WRITERS - {"bootstrap"}) | {"redis"}
    ]
    # Validate the ENTIRE set before starting even one container.
    for item in details["containers"]:
        current = _inspect("container", item["id"])
        labels = current["Config"].get("Labels", {}) or {}
        if (
            current["Id"] != item["id"]
            or current["Image"] != item["image_id"]
            or labels.get("com.docker.compose.project") != state["project"]
            or labels.get("com.docker.compose.service") != item["service"]
        ):
            raise MaintenanceError("BACKUP_SOURCE_CONTAINER_CHANGED")
    for item in sorted(selected, key=lambda item: (item["service"] != "redis", item["service"])):
        if not _inspect("container", item["id"])["State"]["Running"]:
            docker(["start", item["id"]])
    state.update(resumed=True, phase="prior_running_writers_resumed", resumed_at=datetime.now(UTC).isoformat())
    _write(folder / "source-state.json", state)
    return {
        "resumed_services": [item["service"] for item in selected],
        "source_resumed_at": state["resumed_at"],
        "ingress_maintenance_must_remain_until_operator_validation": True,
    }


def _owned(kind, identifier, token):
    item = _inspect(kind, identifier)
    labels = item.get("Labels") if kind != "container" else item["Config"].get("Labels")
    if (labels or {}).get(LABEL) != token:
        raise MaintenanceError("RESTORE_RESOURCE_OWNERSHIP_MISMATCH")


def _validation_limits(policy, kind):
    memory = {
        "postgres": policy.backup.restore_postgres_memory_mib,
        "redis": policy.backup.restore_redis_memory_mib,
        "copy": policy.backup.copy_memory_mib,
    }[kind]
    return [
        "--memory",
        f"{memory}m",
        "--memory-swap",
        f"{memory}m",
        "--cpus",
        str(policy.backup.validation_cpus),
        "--pids-limit",
        "256",
    ]


def cleanup_validation(state):
    """Exact owned IDs only; missing resources are safe, label mismatch is not."""
    for kind in ["container", "volume", "network"]:
        # The token is persisted before the FIRST create. Discovery closes the
        # create-succeeded/acknowledgement-or-state-write-lost window.
        discovered = (
            docker(
                [
                    kind,
                    "ls",
                    *(["--all"] if kind == "container" else []),
                    "--quiet",
                    "--filter",
                    f"label={LABEL}={state['token']}",
                ]
            )
            .decode()
            .split()
        )
        identifiers = list(dict.fromkeys([*state.get(kind, []), *discovered]))
        if len(identifiers) > 20:
            raise MaintenanceError("RESTORE_CLEANUP_RESOURCE_LIMIT")
        for identifier in reversed(identifiers):
            template = (
                "{{.ID}} {{.Names}}"
                if kind == "container"
                else "{{.Name}}"
                if kind == "volume"
                else "{{.ID}} {{.Name}}"
            )
            existing = (
                docker([kind, "ls", *(["--all"] if kind == "container" else []), "--format", template]).decode().split()
            )
            if not any(
                identifier == value or (len(value) >= 12 and identifier.startswith(value)) for value in existing
            ):
                continue
            _owned(kind, identifier, state["token"])
            docker([kind, "rm", *(["--force"] if kind == "container" else []), identifier])


def restore_validate(policy, run_id):
    folder = _backup_folder(policy, policy.backup_id)
    _directory(str(folder))
    raw_manifest = _read(folder / "manifest.json")
    if not policy.backup_manifest_sha256 or hashlib.sha256(raw_manifest).hexdigest() != policy.backup_manifest_sha256:
        raise MaintenanceError("RESTORE_MANIFEST_FINGERPRINT_MISMATCH")
    manifest = json.loads(raw_manifest)
    if (
        manifest.get("version") != 1
        or manifest.get("backup_id") != str(policy.backup_id)
        or manifest.get("redis_image") != REDIS_IMAGE
    ):
        raise MaintenanceError("RESTORE_MANIFEST_CONTRACT_MISMATCH")
    _check_postgres_manifest(policy.backup, manifest)
    total_bytes = 0
    for name in [
        "database.dump",
        "artifacts.json",
        "redis.json",
        "configuration/compose.yml",
        "configuration/deployment.env",
    ]:
        record = manifest["files"][name]
        if (folder / name).resolve() != folder / name:
            raise MaintenanceError("RESTORE_BACKUP_LINK_REJECTED")
        actual, size = backup_io.digest(folder / name)
        if size > policy.backup.max_bytes or (actual, size) != (record["sha256"], record["size"]):
            raise MaintenanceError("RESTORE_BACKUP_INTEGRITY_FAILED")
        total_bytes += size
    for name in ["artifacts", "redis"]:
        total_bytes += backup_io.validate(
            folder / name,
            json.loads(_read(folder / f"{name}.json")),
            max_files=policy.backup.max_files,
            max_bytes=policy.backup.max_bytes,
        )
    if total_bytes > policy.backup.max_bytes:
        raise MaintenanceError("RESTORE_TOTAL_BYTE_LIMIT")
    # Resolve and verify before allocating any disposable target. Exact local
    # IDs cannot be replaced by retagging or fetched from a registry at restore.
    postgres_image_id = _checked_postgres_image(policy.backup)
    token = str(uuid.UUID(str(run_id)))
    prefix = "ss-restore-" + token.replace("-", "")[:20]
    state = {"version": 1, "token": token, "container": [], "volume": [], "network": []}
    state_path = folder / f"validation-{token}.json"
    _write(state_path, state)
    started = time.monotonic()
    try:
        network = docker(["network", "create", "--internal", "--label", f"{LABEL}={token}", prefix]).decode().strip()
        state["network"].append(network)
        _write(state_path, state)
        for name in ["postgres", "artifacts", "redis"]:
            volume = docker(["volume", "create", "--label", f"{LABEL}={token}"]).decode().strip()
            state["volume"].append(volume)
            _write(state_path, state)
        volumes = dict(zip(["postgres", "artifacts", "redis"], state["volume"], strict=True))
        for name in ["artifacts", "redis"]:
            _copy_volume("restore", volumes[name], folder, name, policy)
        user, database = manifest["database"]["user"], manifest["database"]["database"]
        if any(
            not isinstance(value, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", value)
            for value in [user, database]
        ):
            raise MaintenanceError("RESTORE_DATABASE_NAME_INVALID")
        password = uuid.uuid4().hex + uuid.uuid4().hex
        with tempfile.TemporaryDirectory(prefix="share-sentinel-restore-env-") as temporary:
            os.chmod(temporary, 0o700)
            env = Path(temporary) / "postgres.env"
            env.write_text(
                f"POSTGRES_USER={user}\nPOSTGRES_DB={database}\nPOSTGRES_PASSWORD={password}\nPGDATA=/var/lib/postgresql/19/docker\n"
            )
            env.chmod(0o600)
            pg = (
                docker(
                    [
                        "run",
                        "--detach",
                        "--pull",
                        "never",
                        "--name",
                        prefix + "-pg",
                        "--network",
                        network,
                        "--label",
                        f"{LABEL}={token}",
                        *_validation_limits(policy, "postgres"),
                        "--read-only",
                        "--security-opt",
                        "no-new-privileges",
                        "--tmpfs",
                        "/tmp:size=64m,mode=1777",
                        "--tmpfs",
                        "/var/run/postgresql:size=16m,mode=1777",
                        "--env-file",
                        str(env),
                        "--mount",
                        f"type=volume,src={volumes['postgres']},dst=/var/lib/postgresql",
                        "--mount",
                        f"type=bind,src={folder},dst=/backup,readonly",
                        postgres_image_id,
                    ]
                )
                .decode()
                .strip()
            )
        state["container"].append(pg)
        _write(state_path, state)
        wait_postgres(pg, user, database)
        docker(
            [
                "exec",
                pg,
                "pg_restore",
                "-U",
                user,
                "-d",
                database,
                "--exit-on-error",
                "--no-owner",
                "--no-acl",
                "/backup/database.dump",
            ],
            timeout=policy.timeout_seconds,
        )
        expected = manifest["database_state"]
        count_parts = [
            sql.SQL("({}, (SELECT count(*) FROM {}))").format(sql.Literal(name), sql.Identifier("public", name))
            for name in expected["counts"]
        ]
        query = (
            sql.SQL("SELECT json_object_agg(name,amount) FROM (VALUES {}) AS totals(name,amount);")
            .format(sql.SQL(",").join(count_parts))
            .as_string()
        )
        counts = json.loads(_psql(pg, user, database, query))
        if counts != expected["counts"]:
            raise MaintenanceError("RESTORE_DATABASE_COUNTS_MISMATCH")
        for name, values in expected["sequences"].items():
            query = (
                sql.SQL("SELECT json_build_array(last_value,is_called) FROM {};")
                .format(sql.Identifier("public", name))
                .as_string()
            )
            if json.loads(_psql(pg, user, database, query)) != values:
                raise MaintenanceError("RESTORE_DATABASE_SEQUENCES_MISMATCH")
        if (
            _psql(pg, user, database, "SELECT count(*) FROM pg_constraint WHERE contype='f' AND NOT convalidated;")
            != "0"
        ):
            raise MaintenanceError("RESTORE_UNVALIDATED_FOREIGN_KEYS")
        _check_references(folder, expected, json.loads(_read(folder / "artifacts.json")))
        redis = (
            docker(
                [
                    "run",
                    "--detach",
                    "--name",
                    prefix + "-redis",
                    "--network",
                    network,
                    "--label",
                    f"{LABEL}={token}",
                    *_validation_limits(policy, "redis"),
                    "--read-only",
                    "--security-opt",
                    "no-new-privileges",
                    "--tmpfs",
                    "/tmp:size=64m,mode=1777",
                    "--mount",
                    f"type=volume,src={volumes['redis']},dst=/data",
                    REDIS_IMAGE,
                    "redis-server",
                    "--appendonly",
                    "yes",
                ]
            )
            .decode()
            .strip()
        )
        state["container"].append(redis)
        _write(state_path, state)
        end = time.monotonic() + 30
        while True:
            try:
                if docker(["exec", redis, "redis-cli", "--raw", "PING"]).strip() == b"PONG":
                    break
            except MaintenanceError:
                if time.monotonic() >= end:
                    raise MaintenanceError("RESTORE_REDIS_NOT_READY")
            if time.monotonic() >= end:
                raise MaintenanceError("RESTORE_REDIS_NOT_READY")
            time.sleep(0.5)
        restored_key_count = int(docker(["exec", redis, "redis-cli", "--raw", "DBSIZE"]).strip())
        if redis_queue_state(redis) != manifest["redis_queue_state"]:
            raise MaintenanceError("RESTORE_REDIS_QUEUE_STATE_MISMATCH")
        result = {
            "backup_id": str(policy.backup_id),
            "table_count": len(counts),
            "row_count": sum(counts.values()),
            "artifact_reference_count": len(expected["references"]),
            "sequence_count": len(expected["sequences"]),
            "redis_keys_before_backup": manifest["redis_key_count"],
            "redis_keys_after_restore": restored_key_count,
            "redis_expiring_keys_may_differ": True,
            "redis_queue_state_verified": True,
            "redis_queue_verification_scope": "stream_boundaries_groups_consumers_pending_ids_owners_delivery_counts",
            "restore_validation_seconds": round(time.monotonic() - started, 3),
            "backup_age_seconds_at_validation": (
                datetime.now(UTC) - datetime.fromisoformat(manifest["completed_at"])
            ).total_seconds(),
            "application_resume_tested": False,
            "production_rpo_rto_claim": False,
        }
        if policy.backup.validate_resumed_ingestion and expected.get("pending_ingestion"):
            image = manifest.get("worker_image_id", "")
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
                raise MaintenanceError("RESTORE_WORKER_IMAGE_ID_INVALID")
            with tempfile.TemporaryDirectory(prefix="share-sentinel-restore-worker-") as temporary:
                os.chmod(temporary, 0o700)
                env = Path(temporary) / "worker.env"
                env.write_text(
                    f"DATABASE_URL=postgresql://{user}:{password}@{prefix}-pg:5432/{database}\nREDIS_URL=redis://{prefix}-redis:6379/0\nARTIFACT_STORAGE_PATH=/artifacts\n"
                )
                env.chmod(0o600)
                worker = (
                    docker(
                        [
                            "run",
                            "--detach",
                            "--name",
                            prefix + "-worker",
                            "--network",
                            network,
                            "--label",
                            f"{LABEL}={token}",
                            "--read-only",
                            "--cap-drop",
                            "ALL",
                            "--security-opt",
                            "no-new-privileges",
                            "--user",
                            "10001:10001",
                            "--memory",
                            "1g",
                            "--cpus",
                            "2",
                            "--pids-limit",
                            "256",
                            "--tmpfs",
                            "/tmp:size=64m,mode=1777",
                            "--env-file",
                            str(env),
                            "--mount",
                            f"type=volume,src={volumes['artifacts']},dst=/artifacts,readonly",
                            image,
                            "python",
                            "-m",
                            "worker.main",
                        ]
                    )
                    .decode()
                    .strip()
                )
            state["container"].append(worker)
            _write(state_path, state)
            ids = sql.SQL(",").join(sql.Literal(value) for value in expected["pending_ingestion"])
            query = (
                sql.SQL("SELECT json_object_agg(id::text,status::text) FROM scan_runs WHERE id IN ({});")
                .format(ids)
                .as_string()
            )
            end = time.monotonic() + min(120, policy.timeout_seconds / 2)
            while True:
                statuses = json.loads(_psql(pg, user, database, query))
                if (
                    statuses
                    and len(statuses) == len(expected["pending_ingestion"])
                    and all(value == "COMPLETE" for value in statuses.values())
                ):
                    result.update(application_resume_tested=True, resumed_ingestion_count=len(statuses))
                    break
                if any(value == "FAILED" for value in (statuses or {}).values()) or time.monotonic() >= end:
                    raise MaintenanceError("RESTORE_PENDING_INGESTION_NOT_COMPLETED")
                time.sleep(0.5)
            result["restore_validation_seconds"] = round(time.monotonic() - started, 3)
        state["result"] = result
        return result
    finally:
        cleanup_validation(state)
        state["cleaned_at"] = datetime.now(UTC).isoformat()
        _write(state_path, state)


def execute_backup_operation(policy, plan, run_id):
    return cold_backup(policy, plan, run_id) if policy.operation == "backup" else restore_validate(policy, run_id)


def cleanup_recorded_resources(policy, backup_id):
    folder = _backup_folder(policy, backup_id)
    _directory(str(folder))
    cleaned = 0
    paths = sorted(folder.glob("validation-*.json")) + sorted(folder.glob("ss-maint-copy-*.json"))
    if len(paths) > 1000:
        raise MaintenanceError("RESTORE_CLEANUP_RECORD_LIMIT")
    for path in paths:
        state = json.loads(_read(path, 1048576))
        uuid.UUID(state["token"])
        if sum(len(state.get(kind, [])) for kind in ["container", "volume", "network"]) > 20:
            raise MaintenanceError("RESTORE_CLEANUP_RESOURCE_LIMIT")
        cleanup_validation(state)
        state["cleaned_at"] = datetime.now(UTC).isoformat()
        _write(path, state)
        cleaned += 1
    return {"resource_records_checked": cleaned, "source_containers_resumed": False}
