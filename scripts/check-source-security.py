#!/usr/bin/env python3
"""Scan an immutable tracked source tree; emit only bounded reviewed metadata."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import re
import resource
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
BANDIT_VERSION = "1.9.4"
GITLEAKS_VERSION = "8.30.1"
GITLEAKS_BINARY_SHA256 = "88f91962aa2f93ac6ab281d553b9e125f5197bbbce38f9f2437f7299c32e5509"
REPORT_BYTES = 8 * 1024 * 1024
SUMMARY_BYTES = 256 * 1024
MAX_FILES = 10_000
MAX_SOURCE_BYTES = 64 * 1024 * 1024
TARGETS = ("api/app", "worker/worker", "collector", "scripts")


def _limit_files():
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_SOURCE_BYTES, MAX_SOURCE_BYTES))


def run(command, *, cwd, timeout=180, allowed=(0,), capture=False):
    # No inherited scanner config, Python path, proxy or application secrets.
    environment = {k: v for k, v in os.environ.items() if k in {"PATH", "HOME", "SYSTEMROOT", "TMPDIR"}}
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(
            command,
            cwd=cwd,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=output,
            timeout=timeout,
            preexec_fn=_limit_files,
        )
        if result.returncode not in allowed:
            raise ValueError("source security command failed; raw diagnostics withheld")
        if capture:
            output.seek(0)
            data = output.read(REPORT_BYTES + 1)
            if len(data) > REPORT_BYTES:
                raise ValueError("source security metadata exceeds byte budget")
            return data
        return result.returncode


def load_json(path, maximum=REPORT_BYTES):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > maximum:
        raise ValueError("missing or oversized security report")
    return json.loads(path.read_text(encoding="utf-8"))


def source_tree(revision, destination):
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("source revision must be a full Git commit or tree ID")
    # Read raw blobs: git archive applies export-ignore/export-subst attributes,
    # which can omit or transform the very source this gate must inspect.
    listing = run(["git", "ls-tree", "-r", "-z", "--long", revision], cwd=ROOT, timeout=60, capture=True)
    entries, total, names = [], 0, set()
    for row in listing.decode().split("\0"):
        if not row:
            continue
        header, filename = row.split("\t", 1)
        mode, kind, object_id, raw_size = header.split()
        name = PurePosixPath(filename)
        if name.is_absolute() or ".." in name.parts or any(part.lower() == ".env" for part in name.parts):
            raise ValueError("tracked environment file or unsafe source path is outside scope")
        if mode not in {"100644", "100755"} or kind != "blob" or not re.fullmatch(r"[0-9a-f]{40}", object_id):
            raise ValueError("source tree contains a link or unsupported object")
        size = int(raw_size)
        total += size
        if not 0 <= size <= REPORT_BYTES or total > MAX_SOURCE_BYTES or len(entries) >= MAX_FILES or filename in names:
            raise ValueError("source tree exceeds file/byte limits")
        names.add(filename)
        entries.append((filename, object_id, size))
    if not entries:
        raise ValueError("empty source tree")
    # Finish all metadata admission before reading any blob, including .env.
    files = {}
    deadline = time.monotonic() + 60
    for filename, object_id, size in entries:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("source materialization exceeded its budget")
        body = run(["git", "cat-file", "blob", object_id], cwd=ROOT, timeout=remaining, capture=True)
        if len(body) != size:
            raise ValueError("Git blob size differs from admitted metadata")
        target = destination / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
        files[filename] = hashlib.sha256(body).hexdigest()
    return files


def findings(bandit, leaks, hashes, source):
    if not isinstance(bandit, dict) or bandit.get("errors") != [] or not isinstance(bandit.get("results"), list):
        raise ValueError("static scan failed or report is invalid")
    if not isinstance(leaks, list) or len(leaks) + len(bandit["results"]) > 2000:
        raise ValueError("invalid or oversized finding set")
    rows, counts = [], Counter()
    for tool, values in (("bandit", bandit["results"]), ("gitleaks", leaks)):
        for item in values:
            filename = item.get("filename") if tool == "bandit" else item.get("File")
            if not isinstance(filename, str):
                raise ValueError("finding has no source path")
            filename = filename.removeprefix(str(source) + "/").removeprefix("./")
            if filename not in hashes:
                raise ValueError("finding refers to an unscanned file")
            rule = item.get("test_id") if tool == "bandit" else item.get("RuleID")
            line = item.get("line_number") if tool == "bandit" else item.get("StartLine")
            severity = item.get("issue_severity") if tool == "bandit" else "SECRET"
            if (
                not isinstance(rule, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", rule)
                or type(line) is not int
                or line < 1
                or severity not in {"LOW", "MEDIUM", "HIGH", "SECRET"}
            ):
                raise ValueError("invalid finding metadata")
            counts[f"{tool}:{rule}:{severity}"] += 1
            if severity == "LOW":
                continue
            rows.append(
                {
                    "tool": tool,
                    "version": BANDIT_VERSION if tool == "bandit" else GITLEAKS_VERSION,
                    "rule": rule,
                    "file": filename,
                    "line": line,
                    "severity": severity,
                    "source_sha256": hashes[filename],
                }
            )
    return rows, dict(sorted(counts.items()))


def disposition(rows, registry, *, today=None):
    today = today or datetime.now(UTC).date()
    if (
        not isinstance(registry, dict)
        or registry.get("schema_version") != 1
        or not isinstance(registry.get("entries"), list)
    ):
        raise ValueError("invalid security review registry")
    keys = ("tool", "version", "rule", "file", "line", "severity", "source_sha256")
    approved = {}
    for entry in registry["entries"]:
        identity = tuple(entry[key] for key in keys)
        expiry = date.fromisoformat(entry["expires_on"])
        if identity in approved or not isinstance(entry["reason"], str) or not 20 <= len(entry["reason"]) <= 1000:
            raise ValueError("invalid duplicate or unexplained security disposition")
        approved[identity] = expiry
    unreviewed = [row for row in rows if approved.get(tuple(row[key] for key in keys), date.min) < today]
    return {"reviewed": len(rows) - len(unreviewed), "unreviewed": unreviewed}


def require_report_status(bandit_status, gitleaks_status, bandit, leaks):
    # A failed scanner that left an empty/stale report is not a clean scan.
    if bandit_status != int(bool(bandit["results"])) or gitleaks_status != int(bool(leaks)):
        raise ValueError("scanner status does not agree with its report")


def write_summary(path, value):
    data = (json.dumps(value, indent=2) + "\n").encode()
    if len(data) > SUMMARY_BYTES:
        raise ValueError("source security summary exceeds byte budget")
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "wb") as target:
        target.write(data)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True, help="full reviewed Git commit or staged tree ID")
    parser.add_argument("--gitleaks", required=True, type=Path, help="checksum-verified Linux/amd648.30.1 binary")
    parser.add_argument("--output", required=True, type=Path, help="new private summary file")
    args = parser.parse_args(argv)
    output = args.output.absolute()
    started = time.monotonic()
    summary = {
        "schema_version": 1,
        "state": "failed",
        "source_revision": None,
    }
    try:
        if os.name != "posix" or importlib.metadata.version("bandit") != BANDIT_VERSION:
            raise ValueError("dedicated POSIX Bandit1.9.4 environment required")
        if args.gitleaks.is_symlink() or not args.gitleaks.is_file() or args.gitleaks.stat().st_size > 32 * 1024 * 1024:
            raise ValueError("invalid Gitleaks binary")
        if hashlib.sha256(args.gitleaks.read_bytes()).hexdigest() != GITLEAKS_BINARY_SHA256:
            raise ValueError("Gitleaks binary checksum differs from reviewed8.30.1")
        with tempfile.TemporaryDirectory(prefix="ss-source-security-") as temporary:
            work = Path(temporary)
            source = work / "source"
            source.mkdir()
            hashes = source_tree(args.revision, source)
            summary["source_revision"] = args.revision
            if (
                hashes.get("scripts/check-source-security.py")
                != hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
            ):
                raise ValueError("running checker differs from the selected source tree")
            if any(
                not any(name.startswith(target + "/") and name.endswith(".py") for name in hashes) for target in TARGETS
            ):
                raise ValueError("required source security target is absent")
            config = work / "bandit.yml"
            config.write_text("exclude_dirs: []\n")
            ini = work / "bandit.ini"
            ini.write_text("[bandit]\n")
            leak_config = work / "gitleaks.toml"
            leak_config.write_text("[extend]\nuseDefault = true\n")
            ignore = work / "gitleaksignore"
            ignore.write_text("")
            bandit_status = run(
                [
                    sys.executable,
                    "-I",
                    "-m",
                    "bandit",
                    "-q",
                    "-r",
                    *TARGETS,
                    "-x",
                    "collector/tests",
                    "--ignore-nosec",
                    "--ini",
                    str(ini),
                    "-c",
                    str(config),
                    "-f",
                    "json",
                    "-o",
                    str(work / "bandit.json"),
                ],
                cwd=source,
                allowed=(0, 1),
            )
            gitleaks_status = run(
                [
                    str(args.gitleaks.absolute()),
                    "dir",
                    "--no-banner",
                    "--no-color",
                    "--log-level",
                    "error",
                    "--redact=100",
                    "--ignore-gitleaks-allow",
                    "--config",
                    str(leak_config),
                    "--gitleaks-ignore-path",
                    str(ignore),
                    "--timeout",
                    "120",
                    "--report-format",
                    "json",
                    "--report-path",
                    str(work / "gitleaks.json"),
                    str(source),
                ],
                cwd=source,
                timeout=150,
                allowed=(0, 1),
            )
            bandit = load_json(work / "bandit.json")
            leaks = load_json(work / "gitleaks.json")
            rows, counts = findings(bandit, leaks, hashes, source)
            require_report_status(bandit_status, gitleaks_status, bandit, leaks)
            result = disposition(rows, load_json(source / "scripts/security/reviewed-findings.json", SUMMARY_BYTES))
            summary.update(
                state="failed" if result["unreviewed"] else "passed",
                tools={"bandit": BANDIT_VERSION, "gitleaks": GITLEAKS_VERSION},
                files=len(hashes),
                source_tree_sha256=hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest(),
                findings_by_rule=counts,
                **result,
                limitations=[
                    "MEDIUM/HIGH static and all secret matches require exact-version/file-hash/line review with expiry; LOW static counts remain informational.",
                    "Tracked source only; no ignored environment, Git history, live target, runtime exploitability or all-stack clearance.",
                ],
            )
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
        importlib.metadata.PackageNotFoundError,
    ):
        summary["error_code"] = "SOURCE_SECURITY_VALIDATION_FAILED"
    summary["duration_seconds"] = round(time.monotonic() - started, 3)
    try:
        write_summary(output, summary)
    except (OSError, ValueError):
        print(json.dumps({"state": "failed", "error_code": "SOURCE_SECURITY_OUTPUT_UNAVAILABLE"}))
        return 1
    print(json.dumps({"state": summary["state"], "error_code": summary.get("error_code")}))
    return 0 if summary["state"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
