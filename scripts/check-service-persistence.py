#!/usr/bin/env python3
"""Rehearse pinned PostgreSQL/Redis updates on owned synthetic volumes only."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

LABEL = "io.share-sentinel.persistence-check"
OUTPUT_LIMIT = 65536
PATTERNS = {
    "postgres": r"postgres:19\.[0-9]+(?:\.[0-9]+)?@sha256:[0-9a-f]{64}",
    "redis": r"redis:8\.[0-9]+\.[0-9]+@sha256:[0-9a-f]{64}",
}


def command(arguments: list[str], *, timeout: int = 60, check: bool = True) -> subprocess.CompletedProcess:
    import resource

    def file_limit():
        resource.setrlimit(resource.RLIMIT_FSIZE, (OUTPUT_LIMIT, OUTPUT_LIMIT))

    # Bound CLI output before allocating it in memory. The child has a hard
    # per-file kernel limit; a failed/terminated CLI may leave daemon work in
    # flight, which must not be reported as a successful rehearsal.
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            ["docker", *arguments],
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=errors,
            preexec_fn=file_limit,
            shell=False,
        )
        try:
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError("PERSISTENCE_DOCKER_DEADLINE") from exc
            sizes = [os.fstat(stream.fileno()).st_size for stream in (output, errors)]
            if max(sizes) >= OUTPUT_LIMIT:
                raise RuntimeError("PERSISTENCE_COMMAND_OUTPUT_LIMIT")
            output.seek(0)
            errors.seek(0)
            result = subprocess.CompletedProcess(
                ["docker", *arguments], process.returncode, output.read(OUTPUT_LIMIT), errors.read(OUTPUT_LIMIT)
            )
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
    if check and result.returncode:
        raise RuntimeError("PERSISTENCE_DOCKER_OPERATION_FAILED")
    return result


def target_images(compose: Path) -> dict[str, str]:
    # Read only this tracked public manifest, never Compose environment files.
    source = compose.read_text()
    result = {}
    for service, pattern in PATTERNS.items():
        matches = re.findall(r"^\s+image:\s+(" + pattern + r")\s*$", source, flags=re.MULTILINE)
        if len(matches) != 1:
            raise ValueError("Exactly one supported, digest-pinned official service image is required")
        result[service] = matches[0]
    return result


class Rehearsal:
    def __init__(self):
        self.token = uuid.uuid4().hex
        self.prefix = "ss-persistence-" + self.token[:16]
        self.resources: dict[str, list[str]] = {"container": [], "volume": []}

    def volume(self, suffix: str) -> str:
        name = self.prefix + "-" + suffix
        inspected = command(["volume", "inspect", name], check=False)
        if inspected.returncode == 0:
            raise RuntimeError("PERSISTENCE_TARGET_ALREADY_EXISTS")
        if b"no such" not in inspected.stderr.lower():
            raise RuntimeError("PERSISTENCE_VOLUME_INSPECTION_FAILED")
        self.resources["volume"].append(name)
        command(["volume", "create", "--label", f"{LABEL}={self.token}", name])
        identity = json.loads(command(["volume", "inspect", name]).stdout)[0]
        if identity.get("Name") != name or (identity.get("Labels") or {}).get(LABEL) != self.token:
            raise RuntimeError("PERSISTENCE_RESOURCE_OWNERSHIP_MISMATCH")
        return name

    def start(self, image: str, suffix: str, volume: str, postgres: bool = False) -> str:
        name = self.prefix + "-" + suffix
        arguments = [
            "run",
            "--detach",
            "--name",
            name,
            "--label",
            f"{LABEL}={self.token}",
            "--network",
            "none",
            "--read-only",
            "--security-opt",
            "no-new-privileges",
            "--memory",
            "2g" if postgres else "512m",
            "--memory-swap",
            "2g" if postgres else "512m",
            "--cpus",
            "2",
            "--pids-limit",
            "256",
            "--tmpfs",
            "/tmp:size=64m,mode=1777",
        ]
        if postgres:
            arguments += [
                "--tmpfs",
                "/var/run/postgresql:size=16m,mode=1777",
                "--env",
                "POSTGRES_USER=postgres",
                "--env",
                "POSTGRES_DB=synthetic",
                "--env",
                "POSTGRES_PASSWORD=SyntheticPersistenceOnly123",
                "--env",
                "PGDATA=/var/lib/postgresql/19/docker",
                "--mount",
                f"type=volume,src={volume},dst=/var/lib/postgresql",
            ]
        else:
            arguments += ["--mount", f"type=volume,src={volume},dst=/data"]
        arguments += [image]
        if not postgres:
            arguments += ["redis-server", "--appendonly", "yes", "--appendfsync", "always"]
        # Record the unique name before creation so lost acknowledgements can be cleaned.
        self.resources["container"].append(name)
        command(arguments)
        return name

    def remove(self, kind: str, name: str) -> None:
        result = command([kind, "inspect", name], check=False)
        if result.returncode:
            if b"no such" in result.stderr.lower():
                return
            raise RuntimeError("PERSISTENCE_CLEANUP_INSPECTION_FAILED")
        item = json.loads(result.stdout)[0]
        labels = item["Config"].get("Labels") if kind == "container" else item.get("Labels")
        if (labels or {}).get(LABEL) != self.token:
            raise RuntimeError("PERSISTENCE_RESOURCE_OWNERSHIP_MISMATCH")
        command([kind, "rm", *(["--force"] if kind == "container" else []), name])

    def ready(self, name: str, postgres: bool = False) -> None:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            arguments = (
                ["pg_isready", "-h", "127.0.0.1", "-t", "2", "-U", "postgres", "-d", "synthetic"]
                if postgres
                else ["redis-cli", "--raw", "PING"]
            )
            result = command(["exec", name, *arguments], check=False, timeout=5)
            if result.returncode == 0 and (postgres or result.stdout.strip() == b"PONG"):
                return
            time.sleep(0.25)
        raise RuntimeError("PERSISTENCE_SERVICE_NOT_READY")

    @staticmethod
    def pg(name: str, query: str) -> str:
        return (
            command(
                [
                    "exec",
                    name,
                    "psql",
                    "-XAt",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-U",
                    "postgres",
                    "-d",
                    "synthetic",
                    "-c",
                    query,
                ]
            )
            .stdout.decode()
            .strip()
        )

    @staticmethod
    def redis(name: str, *arguments: str):
        return json.loads(command(["exec", name, "redis-cli", "--json", *arguments]).stdout)

    def redis_groups(self, name: str) -> list[dict]:
        rows = self.redis(name, "XINFO", "GROUPS", "ingest_jobs")
        result = []
        for raw in rows:
            row = raw if isinstance(raw, dict) else dict(zip(raw[::2], raw[1::2], strict=True))
            result.append(
                {key: row[key] for key in ("name", "consumers", "pending", "last-delivered-id", "entries-read")}
            )
        return sorted(result, key=lambda row: row["name"])

    def postgres(self, source: str, target: str) -> dict:
        volume = self.volume("pg")
        old = self.start(source, "pg-old", volume, postgres=True)
        self.ready(old, postgres=True)
        self.pg(
            old,
            "CREATE TABLE checkpoint(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,value jsonb NOT NULL); INSERT INTO checkpoint(value) SELECT jsonb_build_object('ordinal',n,'marker','synthetic') FROM generate_series(1,100) n;",
        )
        query = "SELECT json_build_object('rows',(SELECT json_agg(t ORDER BY id) FROM checkpoint t),'sequence',(SELECT last_value FROM checkpoint_id_seq),'version',current_setting('server_version_num'));"
        before = json.loads(self.pg(old, query))
        command(["stop", "--time", "30", old], timeout=45)
        self.remove("container", old)
        new = self.start(target, "pg-new", volume, postgres=True)
        self.ready(new, postgres=True)
        after = json.loads(self.pg(new, query))
        collation = json.loads(
            self.pg(
                new,
                "SELECT json_build_object('stored',datcollversion,'actual',pg_database_collation_actual_version(oid),'provider',datlocprovider) FROM pg_database WHERE datname=current_database();",
            )
        )
        if collation["stored"] != collation["actual"]:
            raise RuntimeError("POSTGRES_COLLATION_REVIEW_REQUIRED")
        if before["rows"] != after["rows"] or before["sequence"] != after["sequence"]:
            raise RuntimeError("POSTGRES_PERSISTENCE_MISMATCH")
        inserted = self.pg(new, 'INSERT INTO checkpoint(value) VALUES(\'{"marker":"post-update"}\') RETURNING id;')
        if inserted.splitlines()[0] != "101":
            raise RuntimeError("POSTGRES_SEQUENCE_NOT_RESUMED")
        command(["restart", "--time", "30", new], timeout=45)
        self.ready(new, postgres=True)
        if self.pg(new, "SELECT count(*) FROM checkpoint") != "101":
            raise RuntimeError("POSTGRES_RESTART_DATA_MISMATCH")
        # Deliberately corrupt only this owned synthetic fixture's version marker.
        # The target must refuse an incompatible PGDATA instead of initializing it.
        command(["stop", "--time", "30", new], timeout=45)
        self.remove("container", new)
        helper = self.prefix + "-pg-marker"
        self.resources["container"].append(helper)
        command(
            [
                "run",
                "--rm",
                "--name",
                helper,
                "--label",
                f"{LABEL}={self.token}",
                "--network",
                "none",
                "--read-only",
                "--memory",
                "128m",
                "--cpus",
                "1",
                "--pids-limit",
                "32",
                "--user",
                "postgres",
                "--mount",
                f"type=volume,src={volume},dst=/var/lib/postgresql",
                "--entrypoint",
                "sh",
                target,
                "-c",
                "printf '18\\n' > /var/lib/postgresql/19/docker/PG_VERSION",
            ]
        )
        refused = self.start(target, "pg-incompatible", volume, postgres=True)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            state = json.loads(command(["container", "inspect", refused]).stdout)[0]["State"]
            if not state["Running"]:
                break
            time.sleep(0.25)
        else:
            raise RuntimeError("POSTGRES_INCOMPATIBLE_DIRECTORY_NOT_REFUSED")
        result = command(["logs", refused])
        logs = result.stdout + result.stderr
        if state["ExitCode"] == 0 or b"database files are incompatible with server" not in logs:
            raise RuntimeError("POSTGRES_INCOMPATIBLE_DIRECTORY_UNEXPECTED_RESULT")
        return {
            "before_rows": 100,
            "after_update_and_restart_rows": 101,
            "sequence_resumed": True,
            "incompatible_version_marker_refused": True,
            "source_version_num": before["version"],
            "target_version_num": after["version"],
            "database_collation": collation,
            "synthetic_rows_sha256": hashlib.sha256(json.dumps(before["rows"], sort_keys=True).encode()).hexdigest(),
        }

    def redis_update(self, source: str, target: str) -> dict:
        volume = self.volume("redis")
        old = self.start(source, "redis-old", volume)
        self.ready(old)
        for n in range(3):
            self.redis(old, "XADD", "ingest_jobs", f"{n + 1}-0", "ordinal", str(n))
        self.redis(old, "XGROUP", "CREATE", "ingest_jobs", "ingest_workers", "0")
        self.redis(
            old,
            "XREADGROUP",
            "GROUP",
            "ingest_workers",
            "synthetic-consumer",
            "COUNT",
            "1",
            "STREAMS",
            "ingest_jobs",
            ">",
        )
        self.redis(old, "XCLAIM", "ingest_jobs", "ingest_workers", "synthetic-consumer", "0", "1-0", "IDLE", "120000")
        self.redis(old, "SET", "durable-synthetic", "retained")
        self.redis(old, "SET", "volatile-synthetic", "expires", "EX", "1")
        entries = self.redis(old, "XRANGE", "ingest_jobs", "-", "+")
        pending = self.redis(old, "XPENDING", "ingest_jobs", "ingest_workers", "-", "+", "10")
        groups = self.redis_groups(old)
        command(["stop", "--time", "30", old], timeout=45)
        self.remove("container", old)
        time.sleep(1.1)
        new = self.start(target, "redis-new", volume)
        self.ready(new)
        for restart in range(2):
            if (
                self.redis(new, "XRANGE", "ingest_jobs", "-", "+") != entries
                or self.redis(new, "GET", "durable-synthetic") != "retained"
                or self.redis(new, "EXISTS", "volatile-synthetic") != 0
            ):
                raise RuntimeError("REDIS_PERSISTENCE_MISMATCH")
            current = self.redis(new, "XPENDING", "ingest_jobs", "ingest_workers", "-", "+", "10")
            if self.redis_groups(new) != groups:
                raise RuntimeError("REDIS_CONSUMER_GROUP_STATE_MISMATCH")
            if [[row[0], row[1], row[3]] for row in current] != [[row[0], row[1], row[3]] for row in pending]:
                raise RuntimeError("REDIS_PENDING_PERSISTENCE_MISMATCH")
            if not restart:
                command(["restart", "--time", "30", new], timeout=45)
                self.ready(new)
        return {
            "aof_entries": 3,
            "pending_entries": 1,
            "pending_owner_and_delivery_count_preserved": True,
            "consumer_group_state_preserved": True,
            "volatile_key_expired": True,
            "durable_key_retained": True,
            "target_restart_verified": True,
        }

    def cleanup(self) -> None:
        failure = False
        for kind in ("container", "volume"):
            for name in reversed(self.resources[kind]):
                try:
                    self.remove(kind, name)
                except Exception:
                    failure = True
        if failure:
            raise RuntimeError("PERSISTENCE_CLEANUP_INCOMPLETE")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-postgres-image", required=True)
    parser.add_argument("--source-redis-image", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    source = {"postgres": args.source_postgres_image, "redis": args.source_redis_image}
    for service, image in source.items():
        if not re.fullmatch(PATTERNS[service], image):
            parser.error("Source images must be supported official images pinned by digest")
    if args.output.exists() or args.output.is_symlink() or not args.output.parent.is_dir():
        parser.error("Output must be a new file in an existing operator-owned directory")
    target = target_images(Path(__file__).resolve().parents[1] / "docker-compose.yml")
    for image in sorted(set(source.values()) | set(target.values())):
        command(["pull", "--platform", "linux/amd64", image], timeout=300)
    rehearsal = Rehearsal()
    report = {
        "schema_version": 1,
        "scope": "synthetic owned volumes; no application or production recovery claim",
        "source_images": source,
        "target_images": target,
        "platform": "linux/amd64",
    }
    report["image_identities"] = {}
    for image in sorted(set(source.values()) | set(target.values())):
        identity = json.loads(command(["image", "inspect", image]).stdout)[0]
        if identity["Os"] != "linux" or identity["Architecture"] != "amd64":
            raise RuntimeError("PERSISTENCE_IMAGE_PLATFORM_MISMATCH")
        report["image_identities"][image] = {key: identity[key] for key in ("Id", "Os", "Architecture")}
    try:
        report["postgres"] = rehearsal.postgres(source["postgres"], target["postgres"])
        report["redis"] = rehearsal.redis_update(source["redis"], target["redis"])
    finally:
        rehearsal.cleanup()
    report["owned_resources_removed"] = True
    descriptor = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    print(json.dumps({"passed": True, "report": str(args.output)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
