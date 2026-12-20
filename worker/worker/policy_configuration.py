"""Freeze one immutable settings revision before a job processes evidence."""

from __future__ import annotations

import json
import uuid
from typing import Any

from worker.policy_contract import (
    CATALOGUE_HASH,
    CATALOGUE_VERSION,
    apply_overrides,
    configuration_hash,
    default_configuration,
    effective_policy,
)


def freeze_policy_snapshot(conn, *, project_id: str, run_id: str | None = None,
                           comparison_id: str | None = None) -> dict[str, Any]:
    """The caller commits this with its claim, before any evidence writes.

    Both publishers and first claimants lock the same active head. The unique
    subject key also makes direct concurrent calls converge on one snapshot.
    Queue project identifiers never authorize this operation.
    """
    if (run_id is None) == (comparison_id is None):
        raise ValueError("Exactly one policy snapshot subject is required")
    project_id = str(uuid.UUID(str(project_id)))
    subject_id = str(uuid.UUID(str(run_id or comparison_id)))
    table, column = ("scan_runs", "run_id") if run_id else ("run_comparisons", "comparison_id")
    subject = conn.execute(f"SELECT project_id::text,created_at FROM {table} WHERE id=%s FOR KEY SHARE",
                           (subject_id,)).fetchone()
    if subject is None or subject[0] != project_id:
        raise ValueError("Policy snapshot subject does not belong to this project")

    def load():
        row = conn.execute(f"""SELECT id::text,configuration_revision,configuration_hash,configuration,legacy_default,catalogue_version,catalogue_hash
            FROM policy_evaluation_snapshots WHERE {column}=%s AND project_id=%s""", (subject_id, project_id)).fetchone()
        if row is None:
            return None
        if row[5] != CATALOGUE_VERSION or row[6] != CATALOGUE_HASH:
            raise ValueError("Policy snapshot catalogue version is unsupported")
        configuration = apply_overrides(row[3], [])
        if configuration_hash(configuration) != row[2]:
            raise ValueError("Policy snapshot hash is invalid")
        return {"id": row[0], "revision": row[1], "configuration_hash": row[2],
                "configuration": configuration, "legacy_default": row[4]}

    persisted = load()
    if persisted is not None:
        return persisted
    defaults = default_configuration()
    conn.execute("""INSERT INTO project_policy_configurations(project_id,revision,configuration_hash,configuration)
        VALUES(%s,0,%s,%s::jsonb) ON CONFLICT(project_id) DO NOTHING""",
        (project_id, configuration_hash(defaults), json.dumps(defaults)))
    head = conn.execute("""SELECT revision,configuration_hash,configuration FROM project_policy_configurations
        WHERE project_id=%s FOR UPDATE""", (project_id,)).fetchone()
    marker = conn.execute("SELECT cutover_at FROM policy_configuration_runtime WHERE singleton=true").fetchone()
    if head is None or marker is None:
        raise RuntimeError("Policy configuration migration is required before processing jobs")
    legacy_default = subject[1] < marker[0]
    configuration = defaults if legacy_default else apply_overrides(head[2], [])
    digest = configuration_hash(configuration)
    if not legacy_default and digest != head[1]:
        raise ValueError("Active policy configuration hash is invalid")
    conn.execute(f"""INSERT INTO policy_evaluation_snapshots(id,project_id,{column},configuration_revision,
        configuration_hash,catalogue_version,catalogue_hash,configuration,legacy_default)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s) ON CONFLICT({column}) DO NOTHING""",
        (str(uuid.uuid4()), project_id, subject_id, 0 if legacy_default else head[0], digest,
         CATALOGUE_VERSION, CATALOGUE_HASH, json.dumps(configuration), legacy_default))
    snapshot = load()
    if snapshot is None:
        raise RuntimeError("Policy snapshot was not persisted")
    return snapshot


def finding_policy_evidence(snapshot: dict[str, Any], policy_id: str) -> dict[str, Any]:
    policy = effective_policy(snapshot["configuration"], policy_id)
    return {"snapshot_id": snapshot["id"], "revision": snapshot["revision"],
            "configuration_hash": snapshot["configuration_hash"], "catalogue_version": CATALOGUE_VERSION,
            "catalogue_hash": CATALOGUE_HASH,
            "legacy_default": snapshot["legacy_default"],
            "effective_policy": {key: policy[key] for key in ["id", "version", "enabled", "severity", "thresholds"]}}
