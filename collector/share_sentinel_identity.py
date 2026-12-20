#!/usr/bin/env python3
"""Export local Windows process-token evidence for explicit SID snapshot import."""

import argparse
import json
import os
from pathlib import Path

from identity_snapshot import write_bundle
from share_sentinel_collector import TOOL_VERSION
from windows_identity import private_windows_open, token_snapshot


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="New private local export file in an operator-controlled directory; never overwrites.",
    )
    parser.add_argument("--expiry-hours", type=int, default=24, choices=range(1, 169))
    args = parser.parse_args(argv)
    try:
        if str(args.output).startswith("\\\\"):
            raise ValueError("windows_export_requires_local_path")
        parts = args.output.parts[1:] if args.output.anchor else args.output.parts
        if os.name == "nt" and any(":" in part or part.endswith((".", " ")) for part in parts):
            raise ValueError("windows_export_alternate_stream_rejected")
        bundle, user_sid = token_snapshot(collector_version=TOOL_VERSION, expiry_hours=args.expiry_hours)
        write_bundle(
            args.output,
            bundle,
            private_open=(lambda path: private_windows_open(path, user_sid)) if os.name == "nt" else None,
        )
        print(
            json.dumps(
                {
                    "contract": bundle["contract"],
                    "nodes": bundle["end"]["node_count"],
                    "edges": bundle["end"]["edge_count"],
                    "remote_smb_identity_asserted": False,
                    "effective_access_computed": False,
                }
            )
        )
        return 0
    except (OSError, ValueError) as exc:
        cleanup_incomplete = str(exc) == "windows_export_empty_target_cleanup_incomplete"
        print(
            json.dumps(
                {
                    "error_code": "WINDOWS_IDENTITY_EXPORT_CLEANUP_INCOMPLETE"
                    if cleanup_incomplete
                    else "WINDOWS_IDENTITY_EXPORT_UNAVAILABLE",
                    "message": (
                        "Export stopped before writing evidence; empty-target cleanup could not be confirmed. Inspect the selected directory and retry in a private local directory."
                        if cleanup_incomplete
                        else "Use native Windows, a private local output directory and a new filename; source or permission limits require operator review."
                    ),
                }
            )
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
