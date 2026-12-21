#!/usr/bin/env python3
"""Run native API and worker recovery contracts with a bounded safe summary.

Install the API, worker and collector development hash locks first. Only the
explicitly supplied disposable loopback PostgreSQL/Redis services are used.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit

DATABASE_VARIABLES = (
    "AUDIT_ATTRIBUTION_TEST_DATABASE_URL",
    "RUN_RETENTION_TEST_DATABASE_URL",
    "SAVED_INVESTIGATION_TEST_DATABASE_URL",
    "EVIDENCE_HISTORY_TEST_DATABASE_URL",
    "NOTIFICATIONS_TEST_DATABASE_URL",
    "POLICY_CONFIGURATION_TEST_DATABASE_URL",
    "MAINTENANCE_TEST_DATABASE_URL",
    "PERFORMANCE_CONTRACT_TEST_DATABASE_URL",
    "SECURITY_TEST_DATABASE_URL",
    "IDENTITY_TEST_DATABASE_URL",
    "DEPENDENCY_RESILIENCE_TEST_DATABASE_URL",
)
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
NATIVE_TEST_PATHS = (
    "tests",
    "../worker/tests/test_comparison_batches_postgres.py",
    "../worker/tests/test_comparison_recovery_postgres.py",
)


def require_clean_source(root: Path) -> None:
    # Production get_settings reads .env relative to the API working directory.
    # Inspect metadata only: never load or modify an existing application env.
    dotenv = root / "api" / ".env"
    if dotenv.exists() or dotenv.is_symlink():
        raise ValueError("native contracts require an isolated source copy without api/.env")


def anchored_output(path: Path) -> Path:
    # Preserve the caller's directory and O_EXCL symlink refusal. resolve()
    # would follow an existing output symlink before write_summary sees it.
    return path.absolute()


def configured_environment(database_url: str, redis_url: str, worker_python: str) -> dict[str, str]:
    database = urlsplit(database_url)
    redis = urlsplit(redis_url)
    if (
        database.scheme != "postgresql+psycopg"
        or database.hostname not in LOOPBACK
        or not re.fullmatch(r"/(share_sentinel_test|ss_contract_[a-z0-9_]{1,48})", database.path)
        or database.query
        or database.fragment
    ):
        raise ValueError("NATIVE_CONTRACT_DATABASE_URL must identify a disposable loopback contract database")
    if redis.scheme != "redis" or redis.hostname not in LOOPBACK or redis.query or redis.fragment:
        raise ValueError("NATIVE_CONTRACT_REDIS_URL must identify disposable loopback Redis")
    interpreter = Path(worker_python)
    if not interpreter.is_absolute() or not interpreter.is_file():
        raise ValueError("native worker interpreter must be an existing absolute path")
    # Keep unrelated deployment settings out of test Settings. These values
    # are public synthetic fixture inputs, never real application credentials.
    result = {key: value for key, value in os.environ.items() if key in {"PATH", "HOME", "SYSTEMROOT", "TMPDIR"}}
    result.update(
        # Preserve default-development Settings assertions. Fixtures that
        # need testing-only behavior pass app_env explicitly themselves.
        APP_ENV="development",
        DATABASE_URL=database_url,
        REDIS_URL=redis_url,
        SECURITY_TEST_REDIS_URL=redis_url,
        DEPENDENCY_RESILIENCE_TEST_REDIS_URL=redis_url,
        SECURITY_TEST_WORKER_PYTHON=str(interpreter),
        PYTHONDONTWRITEBYTECODE="1",
    )
    result.update({name: database_url for name in DATABASE_VARIABLES})
    return result


class Summary:
    """Record aggregate outcomes only; no failure messages or parameter values."""

    def __init__(self) -> None:
        self.outcomes = Counter()
        self.files = defaultdict(Counter)
        self.collection_failed = 0
        self.collection_skipped = 0
        self.file_reports_omitted = 0

    def pytest_collectreport(self, report) -> None:
        self.collection_failed += int(report.failed)
        self.collection_skipped += int(report.skipped)

    def pytest_runtest_logreport(self, report) -> None:
        if report.when != "call" and report.passed:
            return
        outcome = report.outcome
        self.outcomes[outcome] += 1
        # Pytest can assign an empty nodeid file prefix to tests outside its
        # API root. The report's source location still identifies that file.
        location = getattr(report, "location", None)
        path = location[0] if isinstance(location, (tuple, list)) and location else None
        if not isinstance(path, str) or len(path) > 4096:
            path = report.nodeid.partition("::")[0]
        name = path.replace("\\", "/").rsplit("/", 1)[-1]
        if re.fullmatch(r"test_[a-zA-Z0-9_]{1,120}\.py", name) and (name in self.files or len(self.files) < 400):
            self.files[name][outcome] += 1
        else:
            self.file_reports_omitted += 1

    def result(self, exit_code: int, elapsed: float) -> dict:
        skipped = self.outcomes["skipped"] + self.collection_skipped
        passed = (
            exit_code == 0
            and not skipped
            and not self.collection_failed
            and not self.outcomes["failed"]
            and self.outcomes["passed"] > 0
        )
        return {
            "schema_version": 1,
            "scope": "Synthetic native cross-component API/worker/collector contracts",
            "state": "passed" if passed else "failed",
            "pytest_exit_code": exit_code,
            "outcomes": dict(self.outcomes),
            "collection_failed": self.collection_failed,
            "collection_skipped": self.collection_skipped,
            "duration_seconds": round(elapsed, 3),
            "files": {name: dict(counts) for name, counts in sorted(self.files.items())},
            "file_reports_omitted": self.file_reports_omitted,
            "file_coverage_truncated": self.file_reports_omitted > 0,
            "limitations": ["No production, live vendor, Windows/WAM or remote CI acceptance is implied."],
        }


def write_summary(path: Path, summary: dict) -> None:
    data = (json.dumps(summary, indent=2) + "\n").encode()
    if len(data) > 256 * 1024:
        raise ValueError("native summary exceeds its byte budget")
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "wb") as target:
        target.write(data)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    output = anchored_output(args.output)
    root = Path(__file__).resolve().parents[1]
    require_clean_source(root)
    environment = configured_environment(
        os.environ.get("NATIVE_CONTRACT_DATABASE_URL", ""),
        os.environ.get("NATIVE_CONTRACT_REDIS_URL", ""),
        os.environ.get("NATIVE_CONTRACT_WORKER_PYTHON", sys.executable),
    )
    os.environ.clear()
    os.environ.update(environment)
    import pytest

    os.chdir(root / "api")
    summary = Summary()
    started = time.monotonic()
    code = int(pytest.main(["-q", "-p", "no:cacheprovider", "--tb=short", *NATIVE_TEST_PATHS], plugins=[summary]))
    result = summary.result(code, time.monotonic() - started)
    write_summary(output, result)
    return 0 if result["state"] == "passed" else code or 1


if __name__ == "__main__":
    raise SystemExit(main())
