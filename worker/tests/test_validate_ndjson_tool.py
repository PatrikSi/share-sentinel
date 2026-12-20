import gzip
import importlib.util
import json
import subprocess
import sys
import uuid
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def validator_module():
    script_path = Path(__file__).parents[2] / "scripts" / "validate-ndjson.py"
    spec = importlib.util.spec_from_file_location("validate_ndjson_tool", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _records() -> list[dict[str, object]]:
    run_id = str(uuid.uuid4())
    return [
        {
            "type": "run_meta",
            "schema_version": 1,
            "tool": "test",
            "tool_version": "1",
            "run_id": run_id,
            "started_at": "2026-08-24T00:00:00+00:00",
        },
        {
            "type": "run_end",
            "run_id": run_id,
            "finished_at": "2026-08-24T00:00:01+00:00",
            "stats": {"endpoints": 0, "resources": 0, "items": 0, "errors": 0},
        },
    ]


def _write_artifact(path: Path, records: list[dict[str, object]]) -> None:
    with gzip.open(path, "wt", encoding="utf-8", newline="\n") as stream:
        for record in records:
            stream.write(json.dumps(record, separators=(",", ":")))
            stream.write("\n")


def test_json_output_is_machine_readable(tmp_path, monkeypatch, capsys, validator_module) -> None:
    artifact = tmp_path / "artifact.ndjson.gz"
    _write_artifact(artifact, _records())
    monkeypatch.setattr(sys, "argv", ["validate-ndjson.py", "--json", str(artifact)])

    assert validator_module.main() == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "artifact": str(artifact),
        "records": 2,
        "endpoints": 0,
        "resources": 0,
        "items": 0,
        "errors": 0,
    }


def test_default_decompressed_limit_matches_ten_gibibyte_artifact_envelope(validator_module) -> None:
    assert validator_module.DEFAULT_MAX_DECOMPRESSED_BYTES == 10 * 1024 * 1024 * 1024


def test_decompressed_byte_limit_stops_gzip_expansion(tmp_path, validator_module) -> None:
    artifact = tmp_path / "artifact.ndjson.gz"
    _write_artifact(artifact, _records())

    with pytest.raises(ValueError, match="decompressed artifact exceeds"):
        validator_module.validate(artifact, max_record_bytes=1024, max_decompressed_bytes=32)


@pytest.mark.parametrize("schema", [1, 2])
def test_summary_only_cli_uses_only_standard_library(tmp_path, schema) -> None:
    artifact = tmp_path / "artifact.ndjson.gz"
    records = _records()
    if schema == 2:
        records[0].update(schema_version=2, artifact_features=["identity_membership_v1", "direct_permissions_v1"])
        records[1:1] = _identity_records(records[0]["run_id"]) + _permission_records(records[0]["run_id"])
    _write_artifact(artifact, records)
    script = Path(__file__).parents[2] / "scripts" / "validate-ndjson.py"

    result = subprocess.run(
        [sys.executable, "-S", str(script), "--summary-only", "--json", str(artifact)],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["records"] == len(records)


def test_summary_only_rejects_run_id_mismatch(tmp_path, validator_module) -> None:
    records = _records()
    records[-1]["run_id"] = str(uuid.uuid4())
    artifact = tmp_path / "mismatched.ndjson.gz"
    _write_artifact(artifact, records)

    with pytest.raises(ValueError, match="run_id differs"):
        validator_module.validate(artifact, summary_only=True)


def test_summary_only_rejects_duplicate_stream_markers(tmp_path, validator_module) -> None:
    records = _records()
    records.insert(1, dict(records[0]))
    artifact = tmp_path / "duplicate-meta.ndjson.gz"
    _write_artifact(artifact, records)

    with pytest.raises(ValueError, match="exactly one run_meta"):
        validator_module.validate(artifact, summary_only=True)


def test_summary_only_rejects_incorrect_terminal_counts(tmp_path, validator_module) -> None:
    records = _records()
    records[-1]["stats"] = {"endpoints": 0, "resources": 0, "items": 1, "errors": 0}
    artifact = tmp_path / "incorrect-count.ndjson.gz"
    _write_artifact(artifact, records)

    with pytest.raises(ValueError, match=r"stats\.items is 1"):
        validator_module.validate(artifact, summary_only=True)


def _identity_records(run_id):
    from worker import identity_contract as contract

    header = {
        "type": "identity_snapshot",
        "contract": contract.CONTRACT,
        "run_id": run_id,
        "snapshot_id": str(uuid.uuid4()),
        "provider": "entra_id",
        "issuer": {"namespace": "entra_tenant", "id": str(uuid.uuid4()), "cloud": "global"},
        "scope_kind": "selected_groups",
        "roots": [{"native_id": str(uuid.uuid4())}],
        "started_at": "2026-12-20T00:00:00Z",
        "as_of": "2026-12-20T00:00:00Z",
        "expires_at": "2026-12-21T00:00:00Z",
        "provenance": {
            "method": "synthetic",
            "collector": "test",
            "collector_version": "1",
            "consistency": "non_transactional_listing",
        },
    }
    base = {"contract": contract.CONTRACT, "run_id": run_id, "snapshot_id": header["snapshot_id"]}
    nodes = [
        {**base, "type": "identity_node", "identity": identity, "kind": kind}
        for identity, kind in [(header["roots"][0], "group"), ({"native_id": str(uuid.uuid4())}, "user")]
    ]
    normalized = contract.normalize_header(header)
    keys = [contract.normalize_node(node, normalized)["identity_key"] for node in nodes]
    edge = {
        **base,
        "type": "membership_edge",
        "parent_key": keys[0],
        "member_key": keys[1],
        "semantics": "direct_membership",
    }
    end = {
        **base,
        "type": "identity_snapshot_end",
        "completed_at": "2026-12-20T00:00:01Z",
        "node_count": 2,
        "edge_count": 1,
        "retrieval_state": "complete",
        "semantic_completeness": "partial",
    }
    return [header, *nodes, edge, end]


def _permission_records(run_id):
    common = {
        "run_id": run_id,
        "assessment_key": "synthetic-assessment",
        "provider": "smb",
        "semantics": "smb_windows_acl_v1",
        "permission_surface": "smb_filesystem_dacl",
    }
    return [
        {
            **common,
            "type": "permission_assessment",
            "endpoint_key": "synthetic.invalid",
            "resource_name": "Test",
            "method": "synthetic",
            "assessment_state": "partial",
        },
        {**common, "type": "permission_entry"},
    ]


@pytest.mark.parametrize("summary_only", [False, True])
def test_schema2_identity_and_permissions_preserve_inventory_counts(tmp_path, validator_module, summary_only):
    records = _records()
    records[0].update(schema_version=2, artifact_features=["identity_membership_v1", "direct_permissions_v1"])
    records[1:1] = _identity_records(records[0]["run_id"]) + _permission_records(records[0]["run_id"])
    artifact = tmp_path / "schema2.ndjson.gz"
    _write_artifact(artifact, records)
    count, types = validator_module.validate(artifact, summary_only=summary_only)
    assert count == 9 and types["identity_node"] == 2 and types["membership_edge"] == 1
    assert types["permission_assessment"] == types["permission_entry"] == 1
    assert not any(types[name] for name in ["endpoint", "resource", "item", "error"])


@pytest.mark.parametrize("summary_only", [False, True])
@pytest.mark.parametrize("family", ["identity", "permission"])
@pytest.mark.parametrize("schema", [1, 2])
def test_evidence_records_require_matching_schema2_feature(tmp_path, validator_module, summary_only, family, schema):
    records = _records()
    records[0]["schema_version"] = schema
    records[1:1] = (_identity_records if family == "identity" else _permission_records)(records[0]["run_id"])
    artifact = tmp_path / "undeclared.ndjson.gz"
    _write_artifact(artifact, records)
    with pytest.raises(ValueError, match="requires schema_version 2 and declared feature"):
        validator_module.validate(artifact, summary_only=summary_only)


@pytest.mark.parametrize("summary_only", [False, True])
def test_identity_record_hard_limit_applies_even_with_larger_global_record_limit(
    tmp_path, validator_module, summary_only
):
    records = _records()
    records[0].update(schema_version=2, artifact_features=["identity_membership_v1"])
    values = _identity_records(records[0]["run_id"])
    values[1]["display_name"] = "x" * 65536
    records[1:1] = values
    artifact = tmp_path / "oversized-identity.ndjson.gz"
    _write_artifact(artifact, records)
    with pytest.raises(ValueError, match="identity record exceeds 65,536 bytes"):
        validator_module.validate(artifact, max_record_bytes=131072, summary_only=summary_only)


def test_full_mode_checks_identity_fields_and_snapshot_count_without_claiming_graph_storage_checks(
    tmp_path, validator_module
):
    records = _records()
    records[0].update(schema_version=2, artifact_features=["identity_membership_v1"])
    values = _identity_records(records[0]["run_id"])
    values[1]["kind"] = "unrecognized"
    records[1:1] = values
    artifact = tmp_path / "invalid-kind.ndjson.gz"
    _write_artifact(artifact, records)
    with pytest.raises(ValueError, match="identity_node_scope_or_kind_invalid"):
        validator_module.validate(artifact)
    records[1:-1] = [_identity_records(records[0]["run_id"])[0] for _ in range(5)]
    _write_artifact(artifact, records)
    with pytest.raises(ValueError, match="identity_snapshot_run_limit"):
        validator_module.validate(artifact)


def test_validator_identity_type_and_byte_limits_match_current_worker_contract(validator_module):
    from worker import identity_contract, main

    assert validator_module.IDENTITY_RECORD_TYPES == identity_contract.RECORD_TYPES
    assert validator_module.MAX_IDENTITY_RECORD_BYTES == identity_contract.MAX_RECORD_BYTES
    assert validator_module.PERMISSION_RECORD_TYPES == main.PERMISSION_RECORD_TYPES


@pytest.mark.parametrize(
    "header_change",
    [
        {"schema_version": True},
        {"schema_version": 3},
        {"artifact_features": "identity_membership_v1"},
        {"artifact_features": [{}]},
        {"artifact_features": ["identity_membership_v1"]},
    ],
)
def test_summary_mode_rejects_ambiguous_feature_declarations(tmp_path, validator_module, header_change):
    records = _records()
    records[0].update(header_change)
    artifact = tmp_path / "invalid-feature.ndjson.gz"
    _write_artifact(artifact, records)
    with pytest.raises(ValueError, match="schema_version|artifact_features"):
        validator_module.validate(artifact, summary_only=True)
