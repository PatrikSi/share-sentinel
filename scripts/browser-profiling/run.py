#!/usr/bin/env python3
"""Opt-in synthetic browser profiling against disposable local UI images only."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import selectors
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from profile_format import prune  # noqa: E402

BROWSER = (
    "mcr.microsoft.com/playwright:v1.65.1-noble@sha256:1507cbfc550a63a6b7396791ca4f00df17beb56342d2447b3f106c306f525579"
)
NODE = "node:26.15.1-alpine@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33"
IMAGE = re.compile(r"sha256:[0-9a-f]{64}\Z")
SOURCE = re.compile(r"[0-9a-f]{40}\Z")
LABEL = re.compile(r"[a-z][a-z0-9-]{0,23}\Z")
ENGINES = ("chromium", "firefox", "webkit")
LOCAL_ENDPOINT: str | None = None


def variants_from(path: Path) -> list[dict]:
    if path.stat().st_size > 16 * 1024:
        raise ValueError("variant configuration exceeds 16KiB")
    value = json.loads(path.read_text())
    if not isinstance(value, list) or not 1 <= len(value) <= 3:
        raise ValueError("provide one to three local immutable UI image variants")
    labels = set()
    for row in value:
        if not isinstance(row, dict) or set(row) != {"label", "image_id", "source_revision"}:
            raise ValueError("variants require only label, image_id and declared source_revision")
        if not all(isinstance(item, str) for item in row.values()) or not LABEL.fullmatch(row["label"]):
            raise ValueError("variant labels must be bounded lowercase names")
        if (
            row["label"] in labels
            or not IMAGE.fullmatch(row["image_id"])
            or not SOURCE.fullmatch(row["source_revision"])
        ):
            raise ValueError(
                "variants require unique labels, exact local sha256 image IDs and full declared Git revisions"
            )
        labels.add(row["label"])
    return value


def docker(*args: str, timeout: int = 30) -> str:
    # Never inherit deployment configuration or forward application credentials.
    # Docker's own context/auth configuration remains the operator's unchanged.
    environment = os.environ.copy()
    command = ["docker"]
    if LOCAL_ENDPOINT:
        command.extend(["--host", LOCAL_ENDPOINT])
        environment.pop("DOCKER_CONTEXT", None)
        environment.pop("DOCKER_HOST", None)
    process = subprocess.Popen(
        [*command, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment
    )
    output = {"stdout": bytearray(), "stderr": bytearray()}
    deadline = time.monotonic() + timeout
    try:
        with selectors.DefaultSelector() as streams:
            streams.register(process.stdout, selectors.EVENT_READ, "stdout")
            streams.register(process.stderr, selectors.EVENT_READ, "stderr")
            while streams.get_map():
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired("docker", timeout)
                for key, _ in streams.select(max(0, min(0.25, deadline - time.monotonic()))):
                    chunk = os.read(key.fd, 16 * 1024)
                    if not chunk:
                        streams.unregister(key.fileobj)
                        continue
                    output[key.data].extend(chunk)
                    if len(output[key.data]) > (1024 * 1024 if key.data == "stdout" else 64 * 1024):
                        raise RuntimeError("local Docker output exceeded the bounded diagnostic budget")
        if process.wait(timeout=max(0.001, deadline - time.monotonic())):
            raise RuntimeError("local Docker command failed; no raw diagnostics were retained")
        return output["stdout"].decode()
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stdout.close()
        process.stderr.close()


def require_local_docker() -> None:
    """Freeze a local Unix-socket transport without changing Docker settings."""
    global LOCAL_ENDPOINT
    if sys.platform != "linux" or platform.machine() not in {"x86_64", "amd64"}:
        raise ValueError("this pinned profiling environment requires Linux/amd64")
    context = os.environ.get("DOCKER_CONTEXT")
    if context:
        endpoint = docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}", context).strip()
    elif os.environ.get("DOCKER_HOST"):
        endpoint = os.environ["DOCKER_HOST"]
    else:
        context = docker("context", "show").strip()
        endpoint = docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}", context).strip()
    if (
        not endpoint.startswith("unix:///")
        or "\n" in endpoint
        or "\x00" in endpoint
        or not Path(endpoint.removeprefix("unix://")).is_socket()
    ):
        raise ValueError("profiling requires a local Unix Docker socket; remote TCP/SSH contexts are refused")
    LOCAL_ENDPOINT = endpoint


def local_image(reference: str) -> str:
    # inspect does not pull; caller must explicitly prepare pinned images first.
    value = docker("image", "inspect", "--format", "{{.Id}}", reference).strip()
    if not IMAGE.fullmatch(value):
        raise ValueError("local image identity is unavailable")
    if IMAGE.fullmatch(reference) and reference != value:
        raise ValueError("local image identity changed")
    return value


def private_parent(path: Path) -> Path:
    path = path.absolute()
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("profile output path must not traverse symlinks")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("profile parent must be owned by this user with mode0700")
    return path


def mark_interrupted(path: Path) -> None:
    """Leave a killed process identifiable; never manufacture a successful result."""
    manifest = path / "manifest.json"
    if not manifest.exists() and not manifest.is_symlink():
        from datetime import UTC, datetime, timedelta

        created = datetime.now(tz=UTC)
        value = {
            "schema_version": 1,
            "kind": "share-sentinel-private-profile",
            "status": "in_progress",
            "created_at": created.isoformat(),
            "expires_at": (created + timedelta(days=7)).isoformat(),
            "limits": {"rows": 5000, "bytes": 20 * 1024 * 1024, "retention_days": 7},
            "samples": None,
            "metadata": {
                "driver": "playwright-browser",
                "limitations": [
                    "Interrupted before browser profile initialization; no completed measurement is implied."
                ],
            },
        }
        samples = path / "samples.ndjson"
        if not samples.exists() and not samples.is_symlink():
            descriptor = os.open(samples, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(descriptor)
    else:
        if not manifest.is_file() or manifest.is_symlink() or manifest.stat().st_size > 256 * 1024:
            return
        value = json.loads(manifest.read_text())
    if value.get("kind") != "share-sentinel-private-profile" or value.get("status") != "in_progress":
        return
    value["status"] = "interrupted"
    value["samples"] = None
    value.setdefault("metadata", {})["interruption_checkpoint"] = (
        "Browser did not finalize; exact counts and summary unavailable"
    )
    pending = path / "manifest.pending"
    # Only the just-created private profile is admitted here, after its writer
    # container has stopped. A bounded regular pending file is ours to replace.
    if pending.exists() and not pending.is_symlink() and pending.is_file() and pending.stat().st_size <= 256 * 1024:
        pending.unlink()
    descriptor = os.open(pending, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w") as target:
        json.dump(value, target, separators=(",", ":"))
        target.write("\n")
        target.flush()
        os.fsync(target.fileno())
    pending.replace(manifest)


class OwnedResources:
    def __init__(self) -> None:
        self.prefix = "ss-browser-profile-" + uuid.uuid4().hex[:12]
        self.network = self.prefix + "-net"
        self.containers: list[str] = []

    def start(self, role: str, *arguments: str) -> str:
        name = self.prefix + "-" + role
        # Record before launch: a timed-out client may still have created it.
        self.containers.append(name)
        docker(
            "run",
            "--detach",
            "--platform=linux/amd64",
            "--name",
            name,
            "--label",
            "share-sentinel.browser-profile=" + self.prefix,
            "--network",
            self.network,
            "--log-driver=none",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit=512",
            # Docker client proxy defaults may contain operator credentials.
            # Override every standard injected proxy variable explicitly.
            *[
                argument
                for name in (
                    "HTTP_PROXY",
                    "http_proxy",
                    "HTTPS_PROXY",
                    "https_proxy",
                    "FTP_PROXY",
                    "ftp_proxy",
                    "ALL_PROXY",
                    "all_proxy",
                )
                for argument in ("--env", name + "=")
            ],
            "--env",
            "NO_PROXY=*",
            "--env",
            "no_proxy=*",
            *arguments,
        )
        return name

    def cleanup(self) -> bool:
        # A generated label proves ownership even if launch acknowledgement was
        # lost. Never delete a colliding name or resources named in profile data.
        label = "share-sentinel.browser-profile=" + self.prefix
        try:
            containers = docker("ps", "--all", "--quiet", "--filter", "label=" + label).split()
            networks = docker("network", "ls", "--quiet", "--filter", "label=" + label).split()
            if any(not re.fullmatch(r"[0-9a-f]{12,64}", item) for item in containers + networks):
                return False
            if containers:
                docker("rm", "--force", *containers)
            if networks:
                docker("network", "rm", *networks)
            return (
                not docker("ps", "--all", "--quiet", "--filter", "label=" + label).strip()
                and not docker("network", "ls", "--quiet", "--filter", "label=" + label).strip()
            )
        except (RuntimeError, subprocess.TimeoutExpired):
            return False


def run_cohort(args: argparse.Namespace, variants: list[dict]) -> tuple[Path, int]:
    require_local_docker()
    browser_image, node_image = local_image(BROWSER), local_image(NODE)
    for variant in variants:
        local_image(variant["image_id"])
    for package in ("playwright", "playwright-core"):
        metadata = HERE / "node_modules" / package / "package.json"
        if not metadata.is_file() or json.loads(metadata.read_text()).get("version") != "1.65.1":
            raise ValueError("run npm ci --ignore-scripts --omit=optional in scripts/browser-profiling first")
    parent = private_parent(args.output_parent)
    prune(parent)
    profile = parent / ("profile-" + uuid.uuid4().hex)
    profile.mkdir(mode=0o700)
    resources = OwnedResources()
    config = {
        "variants": [{**row, "alias": f"v{i}", "origin": f"http://ui-{i}:3000"} for i, row in enumerate(variants)],
        "browser_image_id": browser_image,
        "fixture_image_id": node_image,
        "repetitions": args.repetitions,
        "deadline_seconds": args.deadline_seconds,
        "smoke": args.smoke,
        "engines": args.engines,
        "host_architecture": platform.machine(),
        "profile_format_sha256": hashlib.sha256((HERE.parent / "profile_format.py").read_bytes()).hexdigest(),
    }
    try:
        with tempfile.TemporaryDirectory(prefix="ss-browser-input-") as temporary:
            inputs = Path(temporary)
            (inputs / "config.json").write_text(json.dumps(config))
            docker(
                "network",
                "create",
                "--internal",
                "--label",
                "share-sentinel.browser-profile=" + resources.prefix,
                resources.network,
            )
            api = resources.start(
                "api",
                "--network-alias",
                "api",
                "--cpus=1",
                "--memory=256m",
                "--user",
                f"{os.getuid()}:{os.getgid()}",
                "--read-only",
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,size=32m",
                "-v",
                f"{HERE}:/harness:ro",
                node_image,
                "node",
                "/harness/fixture-api.mjs",
            )
            for i, variant in enumerate(variants):
                resources.start(
                    f"ui-{i}", "--network-alias", f"ui-{i}", "--cpus=1", "--memory=128m", variant["image_id"]
                )
            probe = (
                "const h=require('node:http');Promise.all("
                + json.dumps([v["origin"] + "/" for v in config["variants"]])
                + ".map(u=>new Promise((resolve,reject)=>{const r=h.get(u,x=>{x.resume();x.statusCode===200?resolve():reject(Error('not ready'))});r.on('error',reject);r.setTimeout(1000,()=>r.destroy(Error('timeout')))}))).catch(()=>process.exitCode=1)"
            )
            for attempt in range(20):
                try:
                    docker("exec", api, "node", "-e", probe, timeout=5)
                    break
                except RuntimeError:
                    if attempt == 19:
                        raise RuntimeError("owned synthetic UI containers did not become ready") from None
                    time.sleep(0.25)
            browser = resources.start(
                "browser",
                "--cpus=2",
                "--memory=2g",
                "--shm-size=512m",
                "--user",
                f"{os.getuid()}:{os.getgid()}",
                "--read-only",
                "--tmpfs",
                "/tmp:rw,nosuid,size=512m",
                "--env",
                "HOME=/tmp",
                "-v",
                f"{HERE}:/harness:ro",
                "-v",
                f"{inputs}:/input:ro",
                "-v",
                f"{profile}:/proof",
                "--workdir",
                "/harness",
                browser_image,
                "node",
                "measure.mjs",
            )
            # Detached wait prevents retaining arbitrary child/browser diagnostics.
            result = docker("wait", browser, timeout=args.deadline_seconds + 60).strip()
            if not re.fullmatch(r"[0-9]{1,3}", result):
                raise RuntimeError("browser exit status is unavailable")
            exit_code = int(result)
    except BaseException:
        for name in resources.containers:
            if name.endswith("-browser"):
                try:
                    docker("kill", "--signal=SIGTERM", name)
                    docker("wait", name, timeout=15)
                except (RuntimeError, subprocess.TimeoutExpired):
                    pass
        raise
    finally:
        cleaned = resources.cleanup()
        mark_interrupted(profile)
        if not cleaned:
            print(json.dumps({"error": "owned_cleanup_incomplete", "owned_label": resources.prefix}), file=sys.stderr)
            raise RuntimeError("owned disposable resource cleanup could not be verified")
    manifest = profile / "manifest.json"
    if not manifest.is_file() or manifest.stat().st_size > 256 * 1024:
        raise RuntimeError("browser did not produce a bounded profile manifest")
    value = json.loads(manifest.read_text())
    return profile, 0 if exit_code == 0 and value.get("status") == "complete" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variants", type=Path, help="JSON list of label/image_id/source_revision; no URLs accepted")
    parser.add_argument("--output-parent", required=True, type=Path, help="private0700 parent for seven-day profiles")
    parser.add_argument(
        "--run", action="store_true", help="explicitly create owned disposable containers or prune profiles"
    )
    parser.add_argument("--prune-only", action="store_true")
    parser.add_argument("--smoke", action="store_true", help="one cold sample per selected engine/image/route")
    parser.add_argument("--engines", nargs="+", choices=ENGINES, default=list(ENGINES))
    parser.add_argument("--repetitions", type=int, choices=range(1, 6), default=3)
    parser.add_argument("--deadline-seconds", type=int, choices=range(15, 901), default=900)
    args = parser.parse_args(argv)
    try:
        if len(set(args.engines)) != len(args.engines):
            raise ValueError("select each browser engine once")
        if args.prune_only:
            if not args.run:
                print("Preview: --run --prune-only removes only expired managed profiles from the named parent")
                return 0
            print(json.dumps({"expired_profiles_removed": prune(private_parent(args.output_parent))}))
            return 0
        if not args.variants:
            raise ValueError("--variants is required for profiling")
        variants = variants_from(args.variants)
        if not args.run:
            print(
                json.dumps(
                    {
                        "state": "preview",
                        "variants": variants,
                        "engines": args.engines,
                        "smoke": args.smoke,
                        "notice": "--run opts in to owned internal containers; no external target or deployment is accepted",
                    }
                )
            )
            return 0
        profile, code = run_cohort(args, variants)
        print(json.dumps({"profile_directory": str(profile), "exit_code": code}))
        return code
    except KeyboardInterrupt:
        print("Interrupted; owned resources cleaned and partial profile retained", file=sys.stderr)
        return 130
    except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired):
        print(
            "Profiling refused or failed; no raw environment, application or browser diagnostics were emitted",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
