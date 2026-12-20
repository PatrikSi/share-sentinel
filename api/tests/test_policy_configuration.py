"""Configuration corpus and API schema bounds (no database required)."""

import copy
import subprocess
import sys
from pathlib import Path

import pytest
from app.policy_contract import (
    POLICY_IDS,
    apply_overrides,
    comparison_candidate,
    configuration_hash,
    default_configuration,
    policy_allows,
    policy_can_resolve,
    run_candidate,
)
from app.routers.policy_configuration import PolicyPreview, PolicyUpdate
from pydantic import ValidationError


def test_catalogue_and_isolated_adapter_copies_have_no_drift():
    subprocess.run([sys.executable, str(Path(__file__).resolve().parents[2] / "scripts/check-policy-contract.py")], check=True)


@pytest.mark.parametrize("overrides", [
    [{"id": "unknown", "enabled": False}],
    [{"id": POLICY_IDS[0], "enabled": "false"}],
    [{"id": POLICY_IDS[0], "enabled": None}],
    [{"id": POLICY_IDS[0], "severity": "urgent"}],
    [{"id": POLICY_IDS[0], "expression": "arbitrary"}],
    [{"id": POLICY_IDS[0], "thresholds": {"invented": 1}}],
    [{"id": POLICY_IDS[2], "thresholds": {"minimum_allowed_capabilities": 0}}],
    [{"id": POLICY_IDS[2], "thresholds": {"minimum_allowed_capabilities": 7}}],
    [{"id": POLICY_IDS[2], "thresholds": {"minimum_allowed_capabilities": True}}],
    [{"id": POLICY_IDS[2], "thresholds": {"minimum_allowed_capabilities": 1.5}}],
    [{"id": POLICY_IDS[0]}, {"id": POLICY_IDS[0]}],
])
def test_overrides_reject_unknown_code_coercion_duplicates_and_unbounded_thresholds(overrides):
    with pytest.raises(ValueError):
        apply_overrides(default_configuration(), overrides)
    with pytest.raises(ValidationError):
        PolicyUpdate(expected_revision=0, policies=overrides)


def test_defaults_and_partial_changes_are_canonical_and_do_not_mutate_the_input():
    defaults = default_configuration()
    before = copy.deepcopy(defaults)
    changed = apply_overrides(defaults, [{"id": POLICY_IDS[0], "enabled": False, "severity": "info"}])
    assert defaults == before
    assert changed["policies"][0]["enabled"] is False
    assert changed["policies"][0]["severity"] == "info"
    assert changed["policies"][1:] == defaults["policies"][1:]
    assert configuration_hash(changed) != configuration_hash(defaults)
    assert apply_overrides(changed, []) == changed
    assert all(policy["enabled"] for policy in default_configuration()["policies"])


@pytest.mark.parametrize("bad", [
    {"schema_version": True}, {"catalogue_version": 2}, {"policies": []},
])
def test_unknown_persisted_versions_and_partial_catalogues_fail_closed(bad):
    configuration = {**default_configuration(), **bad}
    with pytest.raises(ValueError):
        apply_overrides(configuration, [])


@pytest.mark.parametrize("count", range(1, 7))
def test_smb_threshold_suppresses_observation_without_becoming_absence(count):
    configuration = apply_overrides(default_configuration(), [{"id": POLICY_IDS[2], "thresholds": {"minimum_allowed_capabilities": count}}])
    assert policy_allows(configuration, POLICY_IDS[2], {"allowed_capabilities": ["one"]}) is (count == 1)
    assert policy_can_resolve(configuration, POLICY_IDS[2]) is (count == 1)
    disabled = apply_overrides(configuration, [{"id": POLICY_IDS[2], "enabled": False}])
    assert not policy_allows(disabled, POLICY_IDS[2], {"allowed_capabilities": list(range(6))})
    assert not policy_can_resolve(disabled, POLICY_IDS[2])


@pytest.mark.parametrize(("arguments", "expected"), [
    (("appeared", [], "appeared", "unchanged"), "resource.appeared"),
    (("disappeared", [], "disappeared", "unchanged"), "resource.disappeared"),
    (("changed", ["permission_evidence"], "unchanged", "changed"), "permission.evidence_changed"),
    (("indeterminate", [], "indeterminate", "unknown"), "comparison.indeterminate"),
    (("unchanged", [], "unchanged", "indeterminate"), "comparison.indeterminate"),
    (("changed", [], "unchanged", "unchanged"), None),
])
def test_explicit_comparison_policy_corpus(arguments, expected):
    assert comparison_candidate(*arguments) == expected


def test_run_policy_corpus_preserves_explicit_positive_evidence():
    assert run_candidate("sharepoint", "ANONYMOUS", {"scope": "anonymous"}, {})["policy_id"] == POLICY_IDS[0]
    assert run_candidate("sharepoint", "BROAD_INTERNAL", {}, {})["policy_id"] == POLICY_IDS[1]
    assert run_candidate("sharepoint", "UNKNOWN", {}, {}) is None
    assert run_candidate("smb", "UNKNOWN", {}, {"create_file": {"status": "denied"}}) is None
    candidate = run_candidate("smb", "UNKNOWN", {}, {"create_file": {"status": "mixed"}, "delete": {"status": "allowed"}})
    assert candidate["policy_id"] == POLICY_IDS[2]
    assert candidate["summary"]["allowed_capabilities"] == ["create_file", "delete"]
    assert candidate["summary"]["complete"] is False
    assert run_candidate("smb", "UNKNOWN", {}, {"create_file": {"status": {"untrusted": "allowed"}}}) is None


@pytest.mark.parametrize("payload", [{"expected_revision": True}, {"expected_revision": -1},
    {"expected_revision": 0, "note": "x" * 1001}, {"expected_revision": 0, "policies": [{"id": POLICY_IDS[0]}] * 8}])
def test_mutation_schema_rejects_coercion_and_size_overruns(payload):
    with pytest.raises(ValidationError):
        PolicyUpdate(**payload)


def test_preview_is_explicitly_bounded():
    with pytest.raises(ValidationError):
        PolicyPreview(subject={"kind": "project", "id": "00000000-0000-0000-0000-000000000001"}, limit=201)
