"""Bounded configuration for the seven built-in policies, never executable rules.

The worker carries a checked copy because its Docker build context is isolated.
``scripts/check-policy-contract.py`` verifies both adapters and catalogue copies.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

CATALOGUE = json.loads(Path(__file__).with_name("finding-policies-v1.json").read_text(encoding="utf-8"))
CATALOGUE_VERSION = 1
SCHEMA_VERSION = 1
MAX_CONFIGURATION_BYTES = 16384
SEVERITIES = frozenset({"critical", "high", "medium", "low", "info"})
POLICY_IDS = (
    "sharepoint.anonymous_access", "sharepoint.broad_internal_access", "smb.write_observed",
    "resource.appeared", "resource.disappeared", "permission.evidence_changed", "comparison.indeterminate",
)
if CATALOGUE.get("catalogue_version") != CATALOGUE_VERSION or tuple(
    policy["id"] for policy in CATALOGUE["policies"]
) != POLICY_IDS:
    raise RuntimeError("Unsupported built-in policy catalogue")
POLICY_BY_ID = {policy["id"]: policy for policy in CATALOGUE["policies"]}
WRITE_CAPABILITIES = frozenset({"create_file", "create_directory", "modify_file", "delete", "write_acl", "write_owner"})


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


CATALOGUE_HASH = hashlib.sha256(canonical_json(CATALOGUE).encode()).hexdigest()


def configuration_hash(configuration: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(configuration).encode()).hexdigest()


def default_configuration() -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "catalogue_version": CATALOGUE_VERSION, "policies": [
        {"id": policy["id"], "enabled": True, "severity": policy["severity"],
         "thresholds": copy.deepcopy(policy["thresholds"])} for policy in CATALOGUE["policies"]
    ]}


def apply_overrides(configuration: dict[str, Any], overrides: list[dict[str, Any]]) -> dict[str, Any]:
    """Strictly validate persisted state as well as a bounded partial edit."""
    if not isinstance(configuration, dict) or set(configuration) != {"schema_version", "catalogue_version", "policies"}:
        raise ValueError("Invalid policy configuration")
    if type(configuration["schema_version"]) is not int or type(configuration["catalogue_version"]) is not int or configuration["schema_version"] != 1 or configuration["catalogue_version"] != 1:
        raise ValueError("Unsupported policy configuration version")
    persisted = configuration["policies"]
    if not isinstance(persisted, list) or len(persisted) != len(POLICY_IDS):
        raise ValueError("Configuration must contain the seven built-in policies")
    result = default_configuration()
    by_id = {policy["id"]: policy for policy in result["policies"]}
    for edits, complete in [(persisted, True), (overrides, False)]:
        if not isinstance(edits, list) or len(edits) > len(POLICY_IDS):
            raise ValueError("At most seven policy overrides are allowed")
        seen: set[str] = set()
        for edit in edits:
            if not isinstance(edit, dict) or set(edit) - {"id", "enabled", "severity", "thresholds"}:
                raise ValueError("Unsupported policy setting")
            policy_id = edit.get("id")
            if not isinstance(policy_id, str) or policy_id not in by_id or policy_id in seen:
                raise ValueError("Unknown or duplicate policy identifier")
            if complete and set(edit) != {"id", "enabled", "severity", "thresholds"}:
                raise ValueError("Persisted policy configuration is incomplete")
            seen.add(policy_id)
            policy = by_id[policy_id]
            if "enabled" in edit:
                if type(edit["enabled"]) is not bool:
                    raise ValueError("Policy enabled must be a boolean")
                policy["enabled"] = edit["enabled"]
            if "severity" in edit:
                if not isinstance(edit["severity"], str) or edit["severity"] not in SEVERITIES:
                    raise ValueError("Unsupported policy severity")
                policy["severity"] = edit["severity"]
            if "thresholds" in edit:
                thresholds = edit["thresholds"]
                schema = POLICY_BY_ID[policy_id]["threshold_schema"]
                if not isinstance(thresholds, dict) or set(thresholds) - set(schema):
                    raise ValueError("Unsupported policy threshold")
                if complete and set(thresholds) != set(schema):
                    raise ValueError("Persisted policy thresholds are incomplete")
                for key, value in thresholds.items():
                    if type(value) is not int or not schema[key]["minimum"] <= value <= schema[key]["maximum"]:
                        raise ValueError("Policy threshold is outside its supported bounds")
                    policy["thresholds"][key] = value
    if len(canonical_json(result).encode()) > MAX_CONFIGURATION_BYTES:
        raise ValueError("Policy configuration exceeds its byte budget")
    return result


def effective_policy(configuration: dict[str, Any], policy_id: str) -> dict[str, Any]:
    # Explicit known identifiers and metadata; the catalogue cannot supply code.
    return {**POLICY_BY_ID[policy_id], **next(item for item in configuration["policies"] if item["id"] == policy_id)}


def policy_allows(configuration: dict[str, Any], policy_id: str, summary: dict[str, Any]) -> bool:
    policy = effective_policy(configuration, policy_id)
    return policy["enabled"] and (policy_id != "smb.write_observed" or
        len(summary.get("allowed_capabilities", [])) >= policy["thresholds"]["minimum_allowed_capabilities"])


def policy_can_resolve(configuration: dict[str, Any], policy_id: str) -> bool:
    policy = effective_policy(configuration, policy_id)
    # A higher observation threshold does not prove that earlier write access ended.
    return policy["enabled"] and (policy_id != "smb.write_observed" or
        policy["thresholds"]["minimum_allowed_capabilities"] == 1)


def run_candidate(provider: str, exposure: str, exposure_evidence: Any, raw_capabilities: Any) -> dict[str, Any] | None:
    capabilities = raw_capabilities if isinstance(raw_capabilities, dict) else {}
    if provider == "sharepoint" and exposure in {"ANONYMOUS", "BROAD_INTERNAL"}:
        return {"policy_id": "sharepoint.anonymous_access" if exposure == "ANONYMOUS" else "sharepoint.broad_internal_access",
                "state": "exact", "summary": {"exposure": exposure, "positive_evidence": exposure_evidence or {}},
                "limitations": []}
    if provider == "smb":
        allowed = sorted(key for key in WRITE_CAPABILITIES if isinstance(capabilities.get(key), dict)
                         and str(capabilities[key].get("status") or "") in {"allowed", "mixed"})
        if allowed:
            metadata = capabilities.get("_metadata") if isinstance(capabilities.get("_metadata"), dict) else {}
            return {"policy_id": "smb.write_observed", "state": "bounded",
                    "summary": {"allowed_capabilities": allowed, "probe_method": metadata.get("probe_method"),
                                "complete": metadata.get("complete") is True and metadata.get("degraded") is not True},
                    "limitations": ["Capability probes apply only to the assessed identity and tested operations."]}
    return None


def comparison_candidate(change_type: str, categories: Any, structural_state: str, access_state: str) -> str | None:
    if change_type == "appeared" and structural_state == "appeared":
        return "resource.appeared"
    if change_type == "disappeared" and structural_state == "disappeared":
        return "resource.disappeared"
    category_names = {str(value) for value in categories} if isinstance(categories, list) else set()
    if {"access", "permission_evidence"}.intersection(category_names) and change_type != "indeterminate" and access_state == "changed":
        return "permission.evidence_changed"
    if change_type == "indeterminate" or access_state == "indeterminate":
        return "comparison.indeterminate"
    return None
