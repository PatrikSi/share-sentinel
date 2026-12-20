"""Finding persistence, evaluation and progress; process claims stay in main."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import psycopg

from worker.policy_configuration import finding_policy_evidence
from worker.policy_contract import (
    comparison_candidate,
    default_configuration,
    effective_policy,
    policy_allows,
    policy_can_resolve,
    run_candidate,
)


@dataclass(frozen=True)
class MonitoringRuntime:
    policies: dict[str, dict[str, Any]]
    consumer_name: str
    evaluation_batch_size: int
    write_audit: Callable
    provider: Callable
    checkpoint: Callable
    upsert: Callable
    resolve: Callable
    persist: Callable


def _finding_dedupe_key(policy_id: str, source_id: str, subject_key: str) -> str:
    return hashlib.sha256(f"{policy_id}\0{source_id}\0{subject_key}".encode("utf-8")).hexdigest()


def upsert_finding(
    conn: psycopg.Connection,
    *,
    runtime: MonitoringRuntime,
    project_id: str,
    source_id: str,
    policy_id: str,
    subject_key: str,
    resource_identity_key: str | None,
    resource_type: str | None,
    provider: str | None,
    resource_name: str | None,
    run_id: str,
    comparison_id: str | None,
    evidence_state: str,
    evidence: dict[str, Any],
    authoritative_state: bool = True,
    policy_snapshot: dict[str, Any] | None = None,
) -> tuple[str, bool, str]:
    policy = effective_policy(policy_snapshot["configuration"], policy_id) if policy_snapshot else runtime.policies[policy_id]
    if policy_snapshot:
        evidence = {**evidence, "policy_configuration": finding_policy_evidence(policy_snapshot, policy_id)}
    dedupe_key = _finding_dedupe_key(policy_id, source_id, subject_key)
    occurrence_key = hashlib.sha256(
        f"run={run_id}\0comparison={comparison_id or ''}".encode("utf-8")
    ).hexdigest()
    finding_id = str(uuid.uuid4())
    serialized_evidence = json.dumps(evidence, ensure_ascii=True, separators=(",", ":"))
    search_text = " ".join(
        str(value).strip()
        for value in (
            policy_id,
            policy["title"],
            policy["description"],
            provider,
            resource_type,
            resource_name,
        )
        if value is not None and str(value).strip()
    ).casefold()
    prior_row = conn.execute(
        """
        SELECT id::text, status, accepted_risk_expires_at
        FROM findings
        WHERE project_id = %s AND dedupe_key = %s
        FOR UPDATE
        """,
        (project_id, dedupe_key),
    ).fetchone()
    prior_status = str(prior_row[1]) if prior_row is not None else None
    prior_accepted_risk_expires_at = prior_row[2] if prior_row is not None else None
    row = conn.execute(
        """
        INSERT INTO findings (
            id, project_id, source_id, policy_id, policy_version, dedupe_key,
            title, description, severity, status, resource_identity_key,
            resource_type, provider, resource_name, search_text, first_seen_at, last_seen_at,
            resolved_at, latest_run_id, latest_comparison_id, evidence, occurrence_count,
            revision, created_at, updated_at
        ) VALUES (
            %(finding_id)s, %(project_id)s, %(source_id)s, %(policy_id)s,
            %(policy_version)s, %(dedupe_key)s, %(title)s, %(description)s,
            %(severity)s, CASE WHEN %(authoritative_state)s THEN 'open' ELSE 'resolved' END,
            %(resource_identity_key)s, %(resource_type)s, %(provider)s, %(resource_name)s,
            %(search_text)s, (SELECT created_at FROM scan_runs WHERE id = %(run_id)s),
            (SELECT created_at FROM scan_runs WHERE id = %(run_id)s),
            CASE WHEN %(authoritative_state)s THEN NULL
                 ELSE (SELECT created_at FROM scan_runs WHERE id = %(run_id)s) END,
            %(run_id)s, %(comparison_id)s, %(evidence)s::jsonb, 1, 1, NOW(), NOW()
        )
        ON CONFLICT (project_id, dedupe_key) DO UPDATE SET
            policy_version = EXCLUDED.policy_version,
            title = EXCLUDED.title,
            description = EXCLUDED.description,
            severity = CASE WHEN %(authoritative_state)s THEN EXCLUDED.severity ELSE findings.severity END,
            source_id = CASE WHEN %(authoritative_state)s THEN EXCLUDED.source_id ELSE findings.source_id END,
            resource_identity_key = CASE WHEN %(authoritative_state)s
                THEN EXCLUDED.resource_identity_key ELSE findings.resource_identity_key END,
            resource_type = CASE WHEN %(authoritative_state)s
                THEN EXCLUDED.resource_type ELSE findings.resource_type END,
            provider = CASE WHEN %(authoritative_state)s THEN EXCLUDED.provider ELSE findings.provider END,
            resource_name = CASE WHEN %(authoritative_state)s
                THEN EXCLUDED.resource_name ELSE findings.resource_name END,
            search_text = CASE WHEN %(authoritative_state)s THEN EXCLUDED.search_text ELSE findings.search_text END,
            first_seen_at = LEAST(findings.first_seen_at, EXCLUDED.first_seen_at),
            last_seen_at = CASE
                WHEN NOT %(authoritative_state)s THEN findings.last_seen_at
                WHEN EXISTS (
                    SELECT 1 FROM finding_occurrences
                    WHERE finding_id = findings.id AND occurrence_key = %(occurrence_key)s
                ) THEN findings.last_seen_at ELSE GREATEST(findings.last_seen_at, EXCLUDED.last_seen_at)
            END,
            latest_run_id = CASE WHEN %(authoritative_state)s
                THEN EXCLUDED.latest_run_id ELSE findings.latest_run_id END,
            latest_comparison_id = CASE WHEN %(authoritative_state)s
                THEN EXCLUDED.latest_comparison_id ELSE findings.latest_comparison_id END,
            evidence = CASE WHEN %(authoritative_state)s THEN EXCLUDED.evidence ELSE findings.evidence END,
            occurrence_count = findings.occurrence_count + CASE
                WHEN EXISTS (
                    SELECT 1 FROM finding_occurrences
                    WHERE finding_id = findings.id AND occurrence_key = %(occurrence_key)s
                ) THEN 0 ELSE 1
            END,
            revision = findings.revision + CASE
                WHEN EXISTS (
                    SELECT 1 FROM finding_occurrences
                    WHERE finding_id = findings.id AND occurrence_key = %(occurrence_key)s
                ) THEN 0 ELSE 1
            END,
            status = CASE
                WHEN %(authoritative_state)s AND NOT EXISTS (
                    SELECT 1 FROM finding_occurrences
                    WHERE finding_id = findings.id AND occurrence_key = %(occurrence_key)s
                ) AND (
                    findings.status = 'resolved'
                    OR (
                        findings.status = 'accepted_risk'
                        AND findings.accepted_risk_expires_at <= NOW()
                    )
                ) THEN 'open'
                ELSE findings.status
            END,
            resolved_at = CASE
                WHEN %(authoritative_state)s AND NOT EXISTS (
                    SELECT 1 FROM finding_occurrences
                    WHERE finding_id = findings.id AND occurrence_key = %(occurrence_key)s
                ) AND findings.status = 'resolved' THEN NULL
                ELSE findings.resolved_at
            END,
            accepted_risk_expires_at = CASE
                WHEN %(authoritative_state)s
                     AND findings.status = 'accepted_risk'
                     AND findings.accepted_risk_expires_at <= NOW() THEN NULL
                ELSE findings.accepted_risk_expires_at
            END,
            updated_at = CASE
                WHEN EXISTS (
                    SELECT 1 FROM finding_occurrences
                    WHERE finding_id = findings.id AND occurrence_key = %(occurrence_key)s
                ) THEN findings.updated_at ELSE NOW()
            END
        RETURNING id::text, status
        """,
        {
            "finding_id": finding_id,
            "project_id": project_id,
            "source_id": source_id,
            "policy_id": policy_id,
            "policy_version": policy["version"],
            "dedupe_key": dedupe_key,
            "title": policy["title"],
            "description": policy["description"],
            "severity": policy["severity"],
            "resource_identity_key": resource_identity_key,
            "resource_type": resource_type,
            "provider": provider,
            "resource_name": resource_name,
            "search_text": search_text,
            "run_id": run_id,
            "comparison_id": comparison_id,
            "evidence": serialized_evidence,
            "occurrence_key": occurrence_key,
            "authoritative_state": authoritative_state,
        },
    ).fetchone()
    if row is None:
        raise RuntimeError("finding upsert returned no row")
    persisted_finding_id, finding_status = str(row[0]), str(row[1])
    inserted_occurrence = conn.execute(
        """
        INSERT INTO finding_occurrences (
            finding_id, run_id, comparison_id, occurrence_key, policy_id,
            policy_version, evidence_state, evidence, observed_at
        ) VALUES (
            %s, %s, %s, %s, %s, %s, %s, %s::jsonb,
            (SELECT created_at FROM scan_runs WHERE id = %s)
        )
        ON CONFLICT (finding_id, occurrence_key) DO NOTHING
        RETURNING id
        """,
        (
            persisted_finding_id,
            run_id,
            comparison_id,
            occurrence_key,
            policy_id,
            policy["version"],
            evidence_state,
            serialized_evidence,
            run_id,
        ),
    ).fetchone()
    if inserted_occurrence is not None:
        runtime.write_audit(
            conn,
            project_id,
            "FINDING_OBSERVED",
            "finding",
            persisted_finding_id,
            {
                "worker": runtime.consumer_name,
                "policy_id": policy_id,
                "policy_version": policy["version"],
                "source_id": source_id,
                "run_id": run_id,
                "comparison_id": comparison_id,
                "evidence_state": evidence_state,
                "status": finding_status,
                "old_status": prior_status,
                "new_status": finding_status,
                "authoritative_state": authoritative_state,
            },
        )
        if prior_status is not None and prior_status != finding_status and finding_status == "open":
            runtime.write_audit(
                conn,
                project_id,
                "FINDING_AUTO_REOPENED",
                "finding",
                persisted_finding_id,
                {
                    "worker": runtime.consumer_name,
                    "policy_id": policy_id,
                    "policy_version": policy["version"],
                    "source_id": source_id,
                    "run_id": run_id,
                    "comparison_id": comparison_id,
                    "old_status": prior_status,
                    "new_status": finding_status,
                    "old_accepted_risk_expires_at": prior_accepted_risk_expires_at,
                    "reason": "authoritative_recurrence",
                },
            )
    return persisted_finding_id, inserted_occurrence is not None, dedupe_key


def resolve_absent_state_findings(
    conn: psycopg.Connection,
    *,
    runtime: MonitoringRuntime,
    project_id: str,
    source_id: str,
    policy_id: str,
    run_id: str,
    limit: int = 250,
) -> tuple[int, bool]:
    rows = conn.execute(
        """
        WITH candidates AS (
            SELECT finding.id, finding.status AS old_status
            FROM findings AS finding
            WHERE finding.project_id = %s
              AND finding.source_id = %s
              AND finding.policy_id = %s
              AND finding.status <> 'resolved'
              AND NOT EXISTS (
                  SELECT 1
                  FROM finding_occurrences AS occurrence
                  WHERE occurrence.finding_id = finding.id
                    AND occurrence.run_id = %s
              )
            ORDER BY finding.id
            FOR UPDATE SKIP LOCKED
            LIMIT %s
        )
        UPDATE findings AS finding
        SET status = 'resolved', resolved_at = NOW(), accepted_risk_expires_at = NULL,
            updated_at = NOW(), revision = finding.revision + 1
        FROM candidates
        WHERE finding.id = candidates.id
        RETURNING finding.id::text, candidates.old_status
        """,
        (project_id, source_id, policy_id, run_id, max(1, min(int(limit), 1000))),
    ).fetchall()
    for finding_id, old_status in rows:
        runtime.write_audit(
            conn,
            project_id,
            "FINDING_AUTO_RESOLVED",
            "finding",
            str(finding_id),
            {
                "worker": runtime.consumer_name,
                "policy_id": policy_id,
                "source_id": source_id,
                "run_id": run_id,
                "old_status": str(old_status),
                "new_status": "resolved",
            },
        )
    return len(rows), len(rows) >= max(1, min(int(limit), 1000))


def persist_finding_evaluation_progress(
    conn: psycopg.Connection,
    run_id: str,
    progress: dict[str, Any],
    *,
    runtime: MonitoringRuntime,
) -> None:
    conn.execute(
        """
        UPDATE scan_runs
        SET ingest_progress = COALESCE(ingest_progress, '{}'::jsonb)
            || jsonb_build_object(
                'heartbeat_at', NOW(),
                'monitoring_worker', %s::text,
                'monitoring_findings', %s::jsonb
            )
        WHERE id = %s
        """,
        (runtime.consumer_name, json.dumps(progress, ensure_ascii=True, separators=(",", ":")), run_id),
    )


def evaluate_run_findings(
    conn: psycopg.Connection,
    *,
    runtime: MonitoringRuntime,
    project_id: str,
    source_id: str,
    run_id: str,
    shutdown_checkpoint: Callable[[], None] | None = None,
    policy_snapshot: dict[str, Any] | None = None,
) -> dict[str, int]:
    configuration = policy_snapshot["configuration"] if policy_snapshot else default_configuration()
    run_row = conn.execute(
        "SELECT collection_context, ingest_progress FROM scan_runs WHERE id = %s AND project_id = %s",
        (run_id, project_id),
    ).fetchone()
    context = dict(run_row[0]) if run_row and isinstance(run_row[0], dict) else {}
    ingest_progress = dict(run_row[1]) if run_row and isinstance(run_row[1], dict) else {}
    persisted_progress = (
        dict(ingest_progress.get("monitoring_findings"))
        if isinstance(ingest_progress.get("monitoring_findings"), dict)
        else {}
    )
    metadata = context.get("metadata") if isinstance(context.get("metadata"), dict) else {}
    permission_scope_complete = metadata.get("permissions_complete") is True
    structural_scope_complete = metadata.get("structural_complete") is True and context.get("partial") is not True
    context_providers = set(runtime.provider(context).split("+"))
    after_resource_id = int(persisted_progress.get("after_resource_id") or 0)
    observed_count = int(persisted_progress.get("observed") or 0)
    resolved_count = int(persisted_progress.get("resolved") or 0)
    write_capabilities = {"create_file", "create_directory", "modify_file", "delete", "write_acl", "write_owner"}
    if shutdown_checkpoint is not None:
        shutdown_checkpoint()
    while True:
        rows = conn.execute(
            """
            SELECT resource.id, resource.identity_key, resource.resource_type::text,
                   COALESCE(resource.provider, split_part(resource.resource_type::text, '_', 1)) AS provider,
                   resource.name, resource.exposure::text, resource.exposure_evidence,
                   resource.access_capabilities
            FROM resources AS resource
            WHERE resource.run_id = %s
              AND resource.id > %s
              AND (
                    (
                        COALESCE(resource.provider, split_part(resource.resource_type::text, '_', 1)) = 'sharepoint'
                        AND resource.exposure::text IN ('ANONYMOUS', 'BROAD_INTERNAL')
                    )
                    OR (
                        COALESCE(resource.provider, split_part(resource.resource_type::text, '_', 1)) = 'smb'
                        AND EXISTS (
                            SELECT 1
                            FROM jsonb_each(COALESCE(resource.access_capabilities, '{}'::jsonb)) AS capability
                            WHERE capability.key = ANY(%s::text[])
                              AND capability.value->>'status' IN ('allowed', 'mixed')
                        )
                    )
              )
            ORDER BY resource.id
            LIMIT %s
            """,
            (run_id, after_resource_id, sorted(write_capabilities), runtime.evaluation_batch_size),
        ).fetchall()
        if not rows:
            break
        for resource_id, identity_key, resource_type, provider, name, exposure, exposure_evidence, raw_capabilities in rows:
            identity = str(identity_key or hashlib.sha256(f"resource:{resource_id}".encode()).hexdigest())
            candidate = run_candidate(provider, exposure, exposure_evidence, raw_capabilities)
            if candidate is None or not policy_allows(configuration, candidate["policy_id"], candidate["summary"]):
                continue
            policy_id = candidate["policy_id"]
            evidence_state, summary, limitations = candidate["state"], candidate["summary"], candidate["limitations"]
            evidence = {
                "state": evidence_state,
                "summary": summary,
                "refs": {"run_id": run_id, "resource_id": int(resource_id)},
                "limitations": limitations,
            }
            _finding_id, inserted, _dedupe_key = runtime.upsert(
                conn,
                project_id=project_id,
                source_id=source_id,
                policy_id=policy_id,
                subject_key=identity,
                resource_identity_key=identity,
                resource_type=str(resource_type),
                provider=str(provider),
                resource_name=str(name),
                run_id=run_id,
                comparison_id=None,
                policy_snapshot=policy_snapshot,
                evidence_state=evidence_state,
                evidence=evidence,
            )
            observed_count += int(inserted)
        after_resource_id = int(rows[-1][0])
        runtime.persist(
            conn,
            run_id,
            {
                "state": "evaluating",
                "phase": "candidates",
                "after_resource_id": after_resource_id,
                "observed": observed_count,
                "resolved": resolved_count,
            },
        )
        conn.commit()
        runtime.checkpoint(phase="monitoring_candidates_committed", progress=True)
        if shutdown_checkpoint is not None:
            shutdown_checkpoint()

    if shutdown_checkpoint is not None:
        shutdown_checkpoint()
    smb_scope_row = conn.execute(
        """
        SELECT COUNT(*), COALESCE(
            BOOL_AND(
                COALESCE(access_capabilities->'_metadata'->>'complete', 'false') = 'true'
                AND COALESCE(access_capabilities->'_metadata'->>'degraded', 'false') <> 'true'
            ),
            TRUE
        )
        FROM resources
        WHERE run_id = %s
          AND COALESCE(provider, split_part(resource_type::text, '_', 1)) = 'smb'
        """,
        (run_id,),
    ).fetchone()
    smb_resource_count = int(smb_scope_row[0]) if smb_scope_row else 0
    smb_probe_scope_complete = bool(
        smb_scope_row
        and (
            (smb_resource_count == 0 and structural_scope_complete)
            or (smb_resource_count > 0 and smb_scope_row[1] is True)
        )
    )
    resolution_policies: list[str] = []
    if "sharepoint" in context_providers and structural_scope_complete and permission_scope_complete:
        resolution_policies.extend(("sharepoint.anonymous_access", "sharepoint.broad_internal_access"))
    if "smb" in context_providers and structural_scope_complete and smb_probe_scope_complete:
        resolution_policies.append("smb.write_observed")
    resolution_policies = [key for key in resolution_policies if policy_can_resolve(configuration, key)]
    completed_policy_index = int(persisted_progress.get("completed_policy_index") or 0)
    for policy_index, policy_id in enumerate(resolution_policies):
        if policy_index < completed_policy_index:
            continue
        while True:
            resolved, has_more = runtime.resolve(
                conn,
                project_id=project_id,
                source_id=source_id,
                policy_id=policy_id,
                run_id=run_id,
            )
            resolved_count += resolved
            runtime.persist(
                conn,
                run_id,
                {
                    "state": "evaluating",
                    "phase": "resolving",
                    "after_resource_id": after_resource_id,
                    "completed_policy_index": policy_index if has_more else policy_index + 1,
                    "policy_id": policy_id,
                    "observed": observed_count,
                    "resolved": resolved_count,
                },
            )
            conn.commit()
            runtime.checkpoint(phase="monitoring_resolution_committed", progress=True)
            if shutdown_checkpoint is not None:
                shutdown_checkpoint()
            if not has_more:
                break
    # The caller owns the terminal transition. Keeping the last checkpoint in
    # ``evaluating`` lets stale-work discovery recover a process kill until run
    # progress, source coverage, and the terminal audit commit together.
    return {"observed": observed_count, "resolved": resolved_count}


def evaluate_comparison_findings(
    conn: psycopg.Connection,
    *,
    runtime: MonitoringRuntime,
    comparison_id: str,
    project_id: str,
    source_id: str | None,
    current_run_id: str,
    after_id: int = 0,
    limit: int = 500,
    authoritative_state: bool = True,
    policy_snapshot: dict[str, Any] | None = None,
) -> tuple[int, int, bool]:
    configuration = policy_snapshot["configuration"] if policy_snapshot else default_configuration()
    if not source_id:
        return 0, after_id, False
    bounded_limit = max(1, min(int(limit), 5000))
    rows = conn.execute(
        """
        SELECT id, identity_key, change_type, provider, resource_type,
               COALESCE(resource_name_after, resource_name_before),
               change_categories, match_quality, before_snapshot, after_snapshot,
               structural_state, access_state, content_state
        FROM comparison_resource_changes
        WHERE comparison_id = %s
          AND id > %s
          AND (
                (change_type = 'appeared' AND structural_state = 'appeared')
                OR (change_type = 'disappeared' AND structural_state = 'disappeared')
                OR (
                    (change_categories ?| ARRAY['access', 'permission_evidence'])
                    AND change_type <> 'indeterminate'
                    AND access_state = 'changed'
                )
                OR change_type = 'indeterminate'
                OR access_state = 'indeterminate'
          )
        ORDER BY id
        LIMIT %s
        """,
        (comparison_id, after_id, bounded_limit + 1),
    ).fetchall()
    has_more = len(rows) > bounded_limit
    rows = rows[:bounded_limit]
    inserted_count = 0
    for row in rows:
        (
            row_id,
            identity_key,
            change_type,
            provider,
            resource_type,
            resource_name,
            raw_categories,
            match_quality,
            before_snapshot,
            after_snapshot,
            structural_state,
            access_state,
            content_state,
        ) = row
        categories = {str(category) for category in (raw_categories or [])}
        policy_id = comparison_candidate(change_type, raw_categories, structural_state, access_state)
        if policy_id is None or not policy_allows(configuration, policy_id, {}):
            after_id = int(row_id)
            continue
        evidence_state = "indeterminate" if policy_id == "comparison.indeterminate" else (
            "exact" if match_quality == "strong" else "bounded"
        )
        limitations = []
        if evidence_state == "bounded":
            limitations.append("The resource was matched by a location-bound or otherwise non-strong identity.")
        if evidence_state == "indeterminate":
            limitations.append("Collection coverage or evidence compatibility does not support a definitive conclusion.")
        evidence = {
            "state": evidence_state,
            "summary": {
                "change_type": str(change_type),
                "categories": sorted(categories),
                "structural_state": str(structural_state),
                "access_state": str(access_state),
                "content_state": str(content_state),
                "before": before_snapshot or {},
                "after": after_snapshot or {},
            },
            "refs": {"run_id": current_run_id, "comparison_id": comparison_id},
            "limitations": limitations,
        }
        _finding_id, inserted, _dedupe = runtime.upsert(
            conn,
            project_id=project_id,
            source_id=source_id,
            policy_id=policy_id,
            subject_key=str(identity_key),
            resource_identity_key=str(identity_key),
            resource_type=str(resource_type),
            provider=str(provider),
            resource_name=str(resource_name or "resource"),
            run_id=current_run_id,
            comparison_id=comparison_id,
            evidence_state=evidence_state,
            evidence=evidence,
            authoritative_state=authoritative_state,
            policy_snapshot=policy_snapshot,
        )
        inserted_count += int(inserted)
        after_id = int(row_id)
    return inserted_count, after_id, has_more
