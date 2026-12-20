import importlib.util
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("profile_format", Path(__file__).parents[2] / "scripts/profile_format.py")
profile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profile)


def test_sample_allowlist_discards_credentials_queries_bodies_and_paths():
    safe = profile.sanitize_sample(
        {
            "route_template": "/projects/{project_id}/inventory/items",
            "duration_ms": 12.5,
            "cookie": "private",
            "token": "private",
            "url": "https://private/path?q=private",
            "response_body": {"private": "private"},
            "sql": "SELECT private FROM private",
            "path": "/private",
        }
    )
    assert "private" not in json.dumps(safe)
    with pytest.raises(ValueError):
        profile.sanitize_sample({"route_template": "/inventory?q=private"})
    with pytest.raises(ValueError):
        profile.sanitize_sample({"route_template": "/inventory", "sql_fingerprints": ["SELECT private"]})
    with pytest.raises(ValueError):
        profile.sanitize_sample({"route_template": "/inventory", "duration_ms": float("nan")})


def test_explain_summary_preserves_cost_evidence_without_predicate_values():
    safe = profile.sanitize_plan(
        {
            "Execution Time": 12.5,
            "Plan": {
                "Node Type": "Index Scan",
                "Index Name": "ix_items_resource_id",
                "Actual Rows": 100,
                "Actual Loops": 200,
                "Index Cond": "private/path with private-token",
                "Filter": "email=private@example.com",
                "Output": ["private-token"],
                "Shared Read Blocks": 25,
            },
        }
    )
    assert safe["Plan"]["Actual Loops"] == 200 and safe["Plan"]["Shared Read Blocks"] == 25
    assert "private" not in json.dumps(safe)


def test_manifest_metadata_uses_an_allowlist_and_discards_raw_context(tmp_path):
    writer = profile.ProfileWriter(tmp_path)
    destination = writer.close(
        {
            "application_revision": "a" * 40,
            "token": "private-token",
            "url": "https://private/path",
            "limitations": ["private-token"],
            "summary": [
                {"route_template": "/projects/{project_id}/inventory/items", "p95_ms": 12.5, "body": "private-token"}
            ],
        }
    )
    manifest = (destination / "manifest.json").read_text()
    assert "private-token" not in manifest and "https://private" not in manifest and '"p95_ms": 12.5' in manifest


def test_profile_bounds_are_enforced_and_omissions_are_explicit(tmp_path, monkeypatch):
    monkeypatch.setattr(profile, "MAX_ROWS", 2)
    writer = profile.ProfileWriter(tmp_path)
    assert writer.write({"route_template": "/healthz"})
    assert writer.write({"route_template": "/healthz"})
    assert not writer.write({"route_template": "/healthz"})
    destination = writer.close({"scope": "synthetic-only"})
    manifest = json.loads((destination / "manifest.json").read_text())
    assert manifest["samples"]["rows"] == 2 and manifest["samples"]["omitted"] == 1
    assert len((destination / "samples.ndjson").read_text().splitlines()) == 2
    assert (destination / "samples.ndjson").stat().st_mode & 0o777 == 0o600


def test_retention_removes_only_managed_expired_files_without_following_symlinks(tmp_path):
    writer = profile.ProfileWriter(tmp_path)
    path = writer.close({"scope": "synthetic-only"})
    unrelated = tmp_path / "unrelated"
    unrelated.write_text("preserve")
    linked = tmp_path / ("profile-" + "a" * 32)
    linked.symlink_to(path, target_is_directory=True)
    assert profile.prune(tmp_path, now=datetime.now(tz=UTC) + timedelta(days=8)) == 1
    assert unrelated.read_text() == "preserve" and linked.is_symlink()


def test_interrupted_profiles_remain_private_identifiable_and_expire(tmp_path):
    writer = profile.ProfileWriter(tmp_path)
    writer.write({"route_template": "/healthz", "status_code": 200})
    writer.stream.close()  # A failed/killed benchmark never calls close(metadata).
    manifest = json.loads((writer.path / "manifest.json").read_text())
    assert manifest["status"] == "in_progress" and manifest["samples"] is None
    assert (writer.path / "manifest.json").stat().st_mode & 0o777 == 0o600
    (writer.path / "manifest.pending").write_text("interrupted atomic manifest update")
    assert profile.prune(tmp_path, now=datetime.now(tz=UTC) + timedelta(days=8)) == 1


def test_raw_paths_cannot_accidentally_be_used_as_templates():
    for path in ("/projects/private-project/inventory/items", "/private", "/auth/user@example.com"):
        with pytest.raises(ValueError):
            profile.sanitize_sample({"route_template": path})


def test_manifest_budget_is_reserved_even_when_samples_hit_the_byte_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(profile, "MAX_BYTES", profile.MAX_MANIFEST_BYTES + 300)
    writer = profile.ProfileWriter(tmp_path)
    assert writer.write({"route_template": "/healthz"})
    assert not writer.write({"route_template": "/healthz", "sql_fingerprints": ["a" * 64] * 8})
    path = writer.close({})
    assert sum(p.stat().st_size for p in path.iterdir()) <= profile.MAX_BYTES
    assert json.loads((path / "manifest.json").read_text())["status"] == "complete"


def test_empirical_percentiles_use_nearest_rank_for_small_cohorts(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    benchmark_spec = importlib.util.spec_from_file_location(
        "benchmark_app", Path(__file__).parents[2] / "scripts/benchmark-app.py"
    )
    benchmark = importlib.util.module_from_spec(benchmark_spec)
    benchmark_spec.loader.exec_module(benchmark)
    assert benchmark.percentile([1, 2, 100], 0.95) == 100
    assert benchmark.percentile([1, 2, 100], 0.5) == 2
    assert benchmark.percentile(list(range(1, 61)), 0.95) == 57


def test_retention_enumeration_is_bounded_before_materializing_directory_entries(tmp_path, monkeypatch):
    consumed = 0
    original = Path.iterdir

    def bounded(path):
        nonlocal consumed
        if path != tmp_path:
            yield from original(path)
            return
        for _ in range(1001):
            consumed += 1
            if consumed > 1000:
                raise AssertionError("profile retention enumerated beyond its directory budget")
            yield tmp_path / "unrelated"

    monkeypatch.setattr(Path, "iterdir", bounded)
    assert profile.prune(tmp_path) == 0
    assert consumed == 1000


def test_unexpected_profile_contents_do_not_cause_an_unbounded_child_scan(tmp_path, monkeypatch):
    writer = profile.ProfileWriter(tmp_path)
    path = writer.close({})
    original = Path.iterdir
    consumed = 0

    def bounded(candidate):
        nonlocal consumed
        if candidate != path:
            yield from original(candidate)
            return
        for index in range(5):
            consumed += 1
            if consumed > 4:
                raise AssertionError("profile retention scanned too many unexpected child files")
            yield candidate / f"unexpected-{index}"

    monkeypatch.setattr(Path, "iterdir", bounded)
    assert profile.prune(tmp_path, now=datetime.now(tz=UTC) + timedelta(days=8)) == 0
    assert consumed == 4 and path.exists()
