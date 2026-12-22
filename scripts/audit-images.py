#!/usr/bin/env python3
"""Refresh advisory evidence for exact SHA application tags and pinned services.

No deployment is started or changed. Registry failures are retained separately
from vulnerability findings, and every image gets both unfiltered and gate JSON.
"""

import argparse
import json
import os
import re
import subprocess
import tarfile
import uuid
from datetime import UTC, datetime
from pathlib import Path

from service_images import CONTEXTS, build_arguments, built_image, service_images

ROOT = Path(__file__).resolve().parents[1]
SCANNER = "aquasec/trivy:0.77.0@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36"
SCANNER_USER = f"{os.getuid()}:{os.getgid()}"


def run(command: list[str], log: Path, timeout: int = 300) -> int:
    container_name = None
    if command[:2] == ["docker", "run"]:
        container_name = "share-sentinel-advisory-" + uuid.uuid4().hex
        command[2:2] = ["--name", container_name]
    with log.open("w", encoding="utf-8") as output:
        try:
            return subprocess.run(command, stdout=output, stderr=subprocess.STDOUT, timeout=timeout, check=False).returncode
        except subprocess.TimeoutExpired:
            output.write("\nAudit command exceeded its deadline.\n")
            if container_name:
                try:
                    subprocess.run(["docker", "rm", "--force", container_name], stdout=output,
                                   stderr=subprocess.STDOUT, timeout=30, check=False)
                except subprocess.SubprocessError:
                    output.write("Container cleanup also exceeded its deadline.\n")
            return 124


def audit_failed(summary: dict) -> bool:
    return bool(summary.get("error") or summary["database_download_exit"] or any(
        row.get("error") or row.get("scans", {}).get("gate", {}).get("exit", 1)
        or any(scan.get("error") for scan in row.get("scans", {}).values())
        for row in summary["images"]
    ))


def scan_one(name: str, ref: str, output: Path, cache: Path) -> dict:
    result = {"name": name, "requested_ref": ref}
    archive = output / f"{name}.tar"
    try:
        if name in CONTEXTS:
            iid = output / f"{name}.iid"
            command = ["docker", *build_arguments(ROOT, name, iid)]
            result["build_exit"] = run(command, output / f"{name}-build.log")
            if result["build_exit"]:
                result["error"] = "service build failed; no scan assurance"
                return result
            ref = built_image(iid)
            result.update(build_context=CONTEXTS[name], built_image_id=ref)
        else:
            result["pull_exit"] = run(["docker", "pull", ref], output / f"{name}-pull.log")
            if result["pull_exit"]:
                result["error"] = "image unavailable; no scan assurance"
                return result
        info = json.loads(subprocess.check_output(["docker", "image", "inspect", ref], timeout=30))[0]
        result.update(manifest_or_index_id=info["Id"], repo_digests=info.get("RepoDigests", []),
                      platform=f"{info['Os']}/{info['Architecture']}", labels=info["Config"].get("Labels"))
        # Pin the local object after pull/build so a moving tag cannot change export.
        subprocess.run(["docker", "image", "save", "--output", str(archive), info["Id"]], check=True, timeout=120)
        with tarfile.open(archive) as image:
            manifest = json.load(image.extractfile("manifest.json"))
        digest = Path(manifest[0]["Config"]).name.removesuffix(".json")
        result["image_config_id"] = "sha256:" + digest
        result["scans"] = {}
        for mode in ["unfiltered", "gate"]:
            report = output / f"{name}-{mode}.json"
            command = ["docker", "run", "--rm", "--user", SCANNER_USER,
                       "--mount", f"type=bind,src={cache},dst=/cache",
                       "--mount", f"type=bind,src={output},dst=/results", SCANNER, "image",
                       "--cache-dir", "/cache", "--skip-db-update", "--exit-code", "1",
                       "--scanners", "vuln", "--format", "json", "--output", f"/results/{report.name}",
                       "--input", f"/results/{archive.name}"]
            if mode == "gate":
                command += ["--ignore-unfixed", "--severity", "HIGH,CRITICAL"]
            code = run(command, output / f"{name}-{mode}.log")
            scan = {"exit": code, "command": command, "report": report.name}
            if report.exists():
                data = json.loads(report.read_text(encoding="utf-8"))
                if data.get("Metadata", {}).get("ImageID") != result["image_config_id"]:
                    raise ValueError("scanner config identity differs from the exported object")
                vulns = [v for item in data.get("Results", []) for v in item.get("Vulnerabilities", [])]
                scan["occurrences"] = len(vulns)
                scan["unique_ids"] = len({v["VulnerabilityID"] for v in vulns})
                scan["by_severity"] = {severity: sum(v["Severity"] == severity for v in vulns)
                                       for severity in sorted({v["Severity"] for v in vulns})}
                if code not in [0, 1]:
                    scan["error"] = "scanner infrastructure failure; report may be incomplete"
            else:
                scan["error"] = "no scanner report; infrastructure failure"
            result["scans"][mode] = scan
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, tarfile.TarError) as exc:
        result["error"] = f"image audit failed: {exc}"
    finally:
        archive.unlink(missing_ok=True)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--application-tag", required=True, help="Exact published sha-<40 hex> tag")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"sha-[0-9a-f]{40}", args.application_tag):
        parser.error("application tag must be an exact sha-<40 lowercase hex>; mutable latest is not accepted")
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        parser.error("use a new empty output directory so stale reports cannot be reused")
    cache = output / "cache"
    cache.mkdir()
    command = ["docker", "run", "--rm", "--user", SCANNER_USER, "--mount",
               f"type=bind,src={cache},dst=/cache", SCANNER, "image", "--cache-dir", "/cache", "--download-db-only"]
    code = run(command, output / "database-download.log")
    summary = {"observed_at": datetime.now(UTC).isoformat(), "scanner": SCANNER,
               "scope": "Exact pulled artifacts and local service builds; no deployment or exploitability claim",
               "database_download_exit": code, "images": []}
    if not code:
        try:
            metadata = cache / "db/metadata.json"
            summary["database"] = json.loads(metadata.read_text(encoding="utf-8"))
            refs = {component: f"ghcr.io/patriksi/share-sentinel-{component}:{args.application_tag}"
                    for component in ["api", "worker", "ui", "collector"]}
            refs.update(service_images(ROOT / "docker-compose.yml"))
            for name, ref in refs.items():
                summary["images"].append(scan_one(name, ref, output, cache))
                (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        except (OSError, ValueError) as exc:
            summary["error"] = f"database metadata or pinned-image configuration unavailable: {exc}"
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return 1 if audit_failed(summary) else 0


if __name__ == "__main__":
    raise SystemExit(main())
