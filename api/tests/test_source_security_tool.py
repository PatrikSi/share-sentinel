"""Source scan isolation, exact review identity, privacy and truthful failures."""

import importlib.util
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

SPEC = importlib.util.spec_from_file_location(
    "source_security_tool", Path(__file__).parents[2] / "scripts/check-source-security.py"
)
scan = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(scan)


def issue():
    return {
        "filename": "api/app/sample.py",
        "test_id": "B608",
        "line_number": 12,
        "issue_severity": "MEDIUM",
        "code": "SYNTHETIC_SECRET",
        "issue_text": "SYNTHETIC_PASSWORD",
    }


def test_source_findings_never_retain_raw_secret_match_code_or_diagnostic_fields():
    bandit = {"errors": [], "results": [issue()]}
    leaks = [
        {
            "File": "/source/api/app/sample.py",
            "RuleID": "generic-api-key",
            "StartLine": 14,
            "Secret": "SYNTHETIC_SECRET",
            "Match": "SYNTHETIC_PASSWORD",
        }
    ]
    rows, counts = scan.findings(bandit, leaks, {"api/app/sample.py": "a" * 64}, Path("/source"))
    assert len(rows) == 2 and len(counts) == 2
    assert "SYNTHETIC_" not in json.dumps(rows)
    assert rows[0]["source_sha256"] == "a" * 64


@pytest.mark.parametrize(
    "bad", [{"errors": ["synthetic scanner failure"], "results": []}, {"results": []}, {"errors": [], "results": None}]
)
def test_static_parse_or_collection_errors_cannot_become_zero_finding_passes(bad):
    with pytest.raises(ValueError):
        scan.findings(bad, [], {}, Path("/source"))


def test_unscanned_location_is_refused_and_low_static_counts_stay_informational():
    with pytest.raises(ValueError, match="unscanned"):
        scan.findings({"errors": [], "results": [issue()]}, [], {}, Path("/source"))
    rows, counts = scan.findings(
        {"errors": [], "results": [{**issue(), "issue_severity": "LOW"}]},
        [],
        {"api/app/sample.py": "a" * 64},
        Path("/source"),
    )
    assert rows == [] and counts == {"bandit:B608:LOW": 1}


@pytest.mark.parametrize("statuses, reports", [((0, 1), ([], [])), ((1, 0), ([], [])), ((0, 0), ([issue()], []))])
def test_scanner_status_must_agree_with_the_report(statuses, reports):
    with pytest.raises(ValueError, match="status"):
        scan.require_report_status(*statuses, {"results": reports[0]}, reports[1])


def test_review_matches_exact_version_file_bytes_location_and_expiry():
    rows, _ = scan.findings({"errors": [], "results": [issue()]}, [], {"api/app/sample.py": "a" * 64}, Path("/source"))
    registry = {
        "schema_version": 1,
        "entries": [
            {
                **rows[0],
                "expires_on": "2027-03-20",
                "reason": "Reviewed fixed identifier whitelist with separately bound values.",
            }
        ],
    }
    assert scan.disposition(rows, registry, today=date(2026, 12, 21)) == {"reviewed": 1, "unreviewed": []}
    for key, value in [("version", "other"), ("source_sha256", "b" * 64), ("line", 13), ("file", "api/app/other.py")]:
        assert len(scan.disposition([{**rows[0], key: value}], registry, today=date(2026, 12, 21))["unreviewed"]) == 1
    assert scan.disposition(rows, registry, today=date(2027, 3, 21))["reviewed"] == 0
    registry["entries"].append(registry["entries"][0].copy())
    with pytest.raises(ValueError, match="duplicate"):
        scan.disposition(rows, registry)


def test_tracked_dotenv_is_refused_from_path_metadata_before_archive_or_file_read(tmp_path, monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert command[1] == "ls-tree"
        return b"100644 blob " + b"a" * 40 + b" 5\tapi/.env\0"

    monkeypatch.setattr(scan, "run", run)
    with pytest.raises(ValueError, match="environment"):
        scan.source_tree("a" * 40, tmp_path / "source")
    assert len(calls) == 1


def test_source_metadata_refuses_symlinks_without_reading_or_writing_targets(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    calls = []

    def metadata(command, **kwargs):
        calls.append(command)
        return b"120000 blob " + b"a" * 40 + b" 20\tapi/app/linked.py\0"

    monkeypatch.setattr(scan, "run", metadata)
    with pytest.raises(ValueError, match="link"):
        scan.source_tree("a" * 40, source)
    assert len(calls) == 1 and list(source.iterdir()) == []


@pytest.mark.parametrize("attribute", ["export-ignore", "export-subst"])
def test_raw_git_materialization_includes_exact_tracked_bytes_despite_export_attributes(
    tmp_path, monkeypatch, attribute
):
    import subprocess

    repository = tmp_path / "repository"
    repository.mkdir()
    subprocess.run(["git", "-c", "init.defaultBranch=main", "init", str(repository)], capture_output=True, check=True)
    target = repository / "api/app/hidden.py"
    target.parent.mkdir(parents=True)
    body = b"# $Format:%H$\nSYNTHETIC_TRACKED_CONTENT = True\n"
    target.write_bytes(body)
    (repository / ".gitattributes").write_text("api/app/hidden.py " + attribute + "\n")
    subprocess.run(
        ["git", "add", "--", ".gitattributes", "api/app/hidden.py"], cwd=repository, capture_output=True, check=True
    )
    tree = subprocess.check_output(["git", "write-tree"], cwd=repository, text=True).strip()
    revision = subprocess.check_output(
        [
            "git",
            "-c",
            "user.name=Patrik",
            "-c",
            "user.email=patrik@local",
            "commit-tree",
            tree,
            "-m",
            "Synthetic export attribute fixture",
        ],
        cwd=repository,
        text=True,
    ).strip()
    monkeypatch.setattr(scan, "ROOT", repository)
    source = tmp_path / "materialized"
    source.mkdir()
    hashes = scan.source_tree(revision, source)
    assert "api/app/hidden.py" in hashes and (source / "api/app/hidden.py").read_bytes() == body


def test_scan_command_excludes_inherited_configuration_and_withholds_raw_failures(tmp_path, monkeypatch):
    monkeypatch.setenv("GITLEAKS_CONFIG_TOML", "SYNTHETIC_SECRET")
    monkeypatch.setenv("PYTHONPATH", "/unrelated/deployment")
    monkeypatch.setenv("DATABASE_URL", "SYNTHETIC_PASSWORD")

    def run(command, **kwargs):
        assert not {"GITLEAKS_CONFIG_TOML", "PYTHONPATH", "DATABASE_URL"} & kwargs["env"].keys()
        kwargs["stdout"].write(b"SYNTHETIC_SECRET")
        return SimpleNamespace(returncode=2)

    monkeypatch.setattr(scan.subprocess, "run", run)
    with pytest.raises(ValueError) as caught:
        scan.run(["synthetic-scanner"], cwd=tmp_path)
    assert "SYNTHETIC_" not in str(caught.value)


def test_summary_is_private_bounded_and_never_replaces_files_or_symlinks(tmp_path):
    path = tmp_path / "summary.json"
    scan.write_summary(path, {"state": "failed"})
    assert path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        scan.write_summary(path, {})
    link = tmp_path / "linked.json"
    link.symlink_to(path)
    with pytest.raises(FileExistsError):
        scan.write_summary(link, {})
    with pytest.raises(ValueError, match="byte budget"):
        scan.write_summary(tmp_path / "large.json", {"oversize": "x" * scan.SUMMARY_BYTES})
    assert json.loads(path.read_text()) == {"state": "failed"}


@pytest.mark.parametrize("revision", ["SYNTHETIC_PRIVATE_INPUT", "f" * 40])
def test_invalid_revision_is_never_copied_into_failure_artifact(tmp_path, monkeypatch, capsys, revision):
    monkeypatch.setattr(scan.importlib.metadata, "version", lambda _: "unavailable")
    output = tmp_path / "summary.json"
    assert scan.main(["--revision", revision, "--gitleaks", "unused", "--output", str(output)]) == 1
    assert revision not in output.read_text() + capsys.readouterr().out
    assert json.loads(output.read_text())["source_revision"] is None


def test_cli_output_failure_is_safe_and_cannot_report_success(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(scan.importlib.metadata, "version", lambda _: "unavailable")
    output = tmp_path / "SYNTHETIC_PRIVATE_PATH"
    output.write_text("preserve")
    assert scan.main(["--revision", "a" * 40, "--gitleaks", "unused", "--output", str(output)]) == 1
    text = capsys.readouterr().out
    assert "SYNTHETIC_PRIVATE_PATH" not in text
    assert json.loads(text) == {"state": "failed", "error_code": "SOURCE_SECURITY_OUTPUT_UNAVAILABLE"}
    assert output.read_text() == "preserve"
