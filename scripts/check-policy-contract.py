#!/usr/bin/env python3
"""Verify policy metadata and pure evaluator copies in isolated build contexts."""

import argparse
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="Refresh the checked build-context copies")
    args = parser.parse_args()
    for source, destinations in [
        (ROOT / "contracts/finding-policies-v1.json", [ROOT / "api/app/finding-policies-v1.json", ROOT / "worker/worker/finding-policies-v1.json"]),
        (ROOT / "api/app/policy_contract.py", [ROOT / "worker/worker/policy_contract.py"]),
    ]:
        data = source.read_bytes()
        for destination in destinations:
            if args.write:
                destination.write_bytes(data)
            if destination.read_bytes() != data:
                raise SystemExit(f"Policy contract drift: {destination.relative_to(ROOT)}")
        print(f"{source.relative_to(ROOT)} sha256:{hashlib.sha256(data).hexdigest()}")


if __name__ == "__main__":
    main()
