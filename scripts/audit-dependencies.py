#!/usr/bin/env python3
"""Audit every committed Python lock without re-resolving its dependency tree."""

import argparse
import importlib.metadata
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AUDITOR_VERSION = "2.10.1"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if importlib.metadata.version("pip-audit") != AUDITOR_VERSION:
        parser.error(f"pip-audit=={AUDITOR_VERSION} is required")
    subprocess.run([sys.executable, str(ROOT / "scripts/dependencies.py"), "check"], check=True)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    locks = sorted(path for component in ["api", "worker", "collector"]
                   for path in (ROOT / component).glob("requirements*.lock"))
    locks.append(ROOT / "scripts/requirements-tools-linux-py315.lock")
    locks.append(ROOT / "scripts/security/requirements-linux-py315.lock")
    outcomes = []
    for lock in locks:
        relative = str(lock.relative_to(ROOT))
        output = args.output_dir / (relative.replace("/", "-") + ".json")
        command = [sys.executable, "-m", "pip_audit", "--disable-pip", "--no-deps",
                   "--require-hashes", "-r", str(lock), "--format", "json", "--output", str(output)]
        result = subprocess.run(command, check=False)
        outcomes.append({"lock": relative, "exit": result.returncode, "report": output.name})
    summary = {"auditor": f"pip-audit=={AUDITOR_VERSION}", "observed_at": datetime.now(UTC).isoformat(),
               "scope": "Committed name/version trees, including Windows targets; not native Windows execution",
               "results": outcomes}
    (args.output_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return 1 if any(row["exit"] for row in outcomes) else 0


if __name__ == "__main__":
    raise SystemExit(main())
