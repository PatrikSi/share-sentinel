"""Bounded run-owned identity observations, never application access grants."""

import base64
import binascii
import hashlib
import hmac
import json
import time
import uuid
from collections import defaultdict, deque
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import String, case, cast, func, select
from sqlalchemy.orm import Session

from app import identity_contract as contract
from app.config import get_settings
from app.deps import (
    AuthContext,
    lock_project_mutation_actor,
    require_project_role,
    require_token_scopes,
    revalidate_auth_context,
    serialize_actor_mutation,
)
from app.enums import ProjectRole, RunStatus
from app.identity_models import IdentityMembershipEdge, IdentitySnapshot, IdentitySnapshotNode
from app.models import Endpoint, PermissionAssessment, PermissionEntry, PermissionPrincipal, Resource, ScanRun
from app.services.audit import write_audit_event
from app.token_scopes import SCOPE_READ_INVENTORY, SCOPE_READ_RUNS

SCHEMA_VERSION = 1
MAX_PAGE = 200
MAX_PATHS = 10
MAX_EDGES = 1000
MAX_ANALYSIS_STATES = 1000
MAX_PRINCIPALS = 100
MAX_ENTRIES = 200
MAX_RESPONSE_BYTES = 1024 * 1024
CURSOR_TTL_SECONDS = 900
ANALYSIS_SECONDS = 5
_CURSOR_DOMAIN = b"share-sentinel:identity-evidence-cursor:v1\0"
_LIMITS = {
    "page_items": MAX_PAGE,
    "paths": MAX_PATHS,
    "depth": contract.MAX_DEPTH,
    "visited_edges": MAX_EDGES,
    "analysis_states": MAX_ANALYSIS_STATES,
    "acl_principals": MAX_PRINCIPALS,
    "matching_entries": MAX_ENTRIES,
    "response_bytes": MAX_RESPONSE_BYTES,
}


def fail(code: str, message: str, status: int = 400):
    raise HTTPException(status, {"code": code, "message": message})


def _stored_invalid():
    fail(
        "IDENTITY_EVIDENCE_INVALID",
        "Stored identity evidence is unavailable; an operator must inspect its diagnostics.",
        503,
    )


def _bounded_json(expression, maximum):
    return case((func.octet_length(cast(expression, String)) <= maximum, expression), else_=None)


def _bounded_text(expression, maximum):
    return case((func.octet_length(expression) <= maximum, expression), else_=None)


def _utc(value):
    if not isinstance(value, datetime) or value.tzinfo is None:
        _stored_invalid()
    return value.astimezone(UTC)


def _cursor(scope: dict, after: str):
    payload = contract.canonical(
        {
            "v": SCHEMA_VERSION,
            "scope": scope,
            "after": after,
            "expires": int(datetime.now(UTC).timestamp()) + CURSOR_TTL_SECONDS,
        }
    )
    signature = hmac.digest(get_settings().token_pepper.encode(), _CURSOR_DOMAIN + payload, "sha256")
    return base64.urlsafe_b64encode(payload + signature).decode().rstrip("=")


def _after(cursor: str | None, scope: dict):
    if cursor is None:
        return None
    try:
        if not isinstance(cursor, str) or not 1 <= len(cursor) <= 2048:
            raise ValueError
        raw = base64.b64decode((cursor + "=" * (-len(cursor) % 4)).encode("ascii"), altchars=b"-_", validate=True)
        if not 33 <= len(raw) <= 1536:
            raise ValueError
        payload, signature = raw[:-32], raw[-32:]
        expected = hmac.digest(get_settings().token_pepper.encode(), _CURSOR_DOMAIN + payload, "sha256")
        if not hmac.compare_digest(signature, expected):
            raise ValueError
        value = json.loads(payload)
        if (
            not isinstance(value, dict)
            or set(value) != {"v", "scope", "after", "expires"}
            or type(value["v"]) is not int
            or value["v"] != SCHEMA_VERSION
        ):
            raise ValueError
        if value["scope"] != scope or not isinstance(value["after"], str) or len(value["after"]) > 64:
            raise ValueError
        if (
            not isinstance(value["expires"], int)
            or isinstance(value["expires"], bool)
            or value["expires"] <= datetime.now(UTC).timestamp()
        ):
            raise ValueError
        return value["after"]
    except (ValueError, UnicodeError, TypeError, binascii.Error, json.JSONDecodeError):
        fail(
            "IDENTITY_CURSOR_INVALID",
            "This identity page cursor is invalid, expired or belongs to another evidence scope.",
        )


def _run_columns():
    return [
        ScanRun.id,
        ScanRun.status,
        ScanRun.artifact_sha256,
        _bounded_text(ScanRun.artifact_key, 2048).label("artifact_key"),
        _bounded_text(ScanRun.collection_context["tenant_id"].astext, 36).label("tenant_id"),
        _bounded_text(ScanRun.collection_context["cloud"].astext, 16).label("cloud"),
        _bounded_text(
            ScanRun.collection_context["metadata"]["collection"]["target_scope"]["graph_cloud"].astext, 16
        ).label("scope_cloud"),
        _bounded_text(ScanRun.collection_context["metadata"]["identity_assessment"]["state"].astext, 24).label(
            "identity_state"
        ),
        ScanRun.collection_context["artifact_features"].contains([contract.CONTRACT]).label("identity_declared"),
    ]


def _run_epoch(row):
    return contract.fingerprint(
        [
            row.artifact_key,
            row.artifact_sha256,
            row.status.value,
            row.identity_state,
            row.tenant_id,
            row.cloud,
            row.scope_cloud,
            row.identity_declared,
        ]
    )


class ReadContext:
    def __init__(self, db: Session, project_id: uuid.UUID, run_id: uuid.UUID, auth: AuthContext):
        db.expire_all()
        auth = revalidate_auth_context(auth, db)
        require_token_scopes(SCOPE_READ_RUNS, SCOPE_READ_INVENTORY)(auth)
        require_project_role(project_id, ProjectRole.VIEWER, auth, db)
        self.db, self.project_id, self.run_id, self.auth = db, project_id, run_id, auth
        self.deadline = time.monotonic() + ANALYSIS_SECONDS
        row = db.execute(
            select(*_run_columns()).where(ScanRun.id == run_id, ScanRun.project_id == project_id)
        ).one_or_none()
        if row is None:
            fail("IDENTITY_RUN_NOT_FOUND", "Run not found.", 404)
        if row.status not in {RunStatus.COMPLETE, RunStatus.FAILED}:
            fail(
                "IDENTITY_INGEST_PENDING",
                "Identity evidence is not published until ingestion reaches a terminal state.",
                409,
            )
        self.run = row
        self.artifact_epoch = _run_epoch(row)

    def check(self):
        if time.monotonic() >= self.deadline:
            fail(
                "IDENTITY_ANALYSIS_DEADLINE",
                "Identity analysis reached its time limit; retry with a narrower selection.",
                503,
            )

    def scope(self, operation, *, snapshot=None, filters=None):
        return {
            "operation": operation,
            "project": str(self.project_id),
            "run": str(self.run_id),
            "artifact_epoch": self.artifact_epoch,
            "snapshot": str(snapshot["id"]) if snapshot else None,
            "digest": snapshot["digest"] if snapshot else None,
            "consumer_status": _consumer_status(snapshot) if snapshot else None,
            "filter": filters or {},
        }

    def finish(self, action, build, *, snapshot=None, snapshot_set=None, metadata=None):
        self.check()
        # All expensive analysis precedes locks. This explicit release phase
        # fences a re-upload and rechecks the actor after any run-row wait.
        serialize_actor_mutation(self.auth, self.db)
        current = self.db.execute(
            select(*_run_columns())
            .where(ScanRun.id == self.run_id, ScanRun.project_id == self.project_id)
            .with_for_update(key_share=True)
        ).one_or_none()
        self.auth = lock_project_mutation_actor(
            self.auth, self.db, self.project_id, ProjectRole.VIEWER, SCOPE_READ_RUNS, SCOPE_READ_INVENTORY
        )
        if (
            current is None
            or current.status not in {RunStatus.COMPLETE, RunStatus.FAILED}
            or _run_epoch(current) != self.artifact_epoch
        ):
            fail(
                "IDENTITY_EVIDENCE_CHANGED", "Run evidence changed during this read; reload it before continuing.", 409
            )
        if snapshot is not None:
            row = (
                self.db.execute(
                    select(
                        IdentitySnapshot.digest,
                        IdentitySnapshot.state,
                        IdentitySnapshot.consumer_errors,
                        IdentitySnapshot.consumed_retrieval,
                        IdentitySnapshot.semantic_completeness,
                        IdentitySnapshot.temporal_valid,
                    ).where(IdentitySnapshot.id == snapshot["id"], IdentitySnapshot.run_id == self.run_id)
                )
                .mappings()
                .one_or_none()
            )
            if (
                row is None
                or row["digest"] != snapshot["digest"]
                or _consumer_status(row) != _consumer_status(snapshot)
            ):
                fail("IDENTITY_EVIDENCE_CHANGED", "The identity snapshot changed; reload it before continuing.", 409)
        if snapshot_set is not None and _snapshot_set(self.db, self.run_id) != snapshot_set:
            fail("IDENTITY_EVIDENCE_CHANGED", "The identity snapshot list changed; reload it before continuing.", 409)
        self.check()
        payload = build(datetime.now(UTC))
        if len(contract.canonical(payload)) > MAX_RESPONSE_BYTES:
            fail(
                "IDENTITY_RESPONSE_LIMIT",
                "Identity output exceeds the response limit; use the bounded detail pages.",
                413,
            )
        write_audit_event(
            self.db,
            action=action,
            object_type="identity_snapshot",
            object_id=str(snapshot["id"] if snapshot else self.run_id),
            actor_user_id=self.auth.user_id,
            actor_token_id=self.auth.token_id,
            project_id=self.project_id,
            metadata={"contract": contract.CONTRACT, "run_id": str(self.run_id), **(metadata or {})},
        )
        self.db.commit()
        return payload


def _consumer_status(snapshot):
    return contract.fingerprint(
        [
            snapshot[field]
            for field in ["state", "consumer_errors", "consumed_retrieval", "semantic_completeness", "temporal_valid"]
        ]
    )


def _snapshot_set(db, run_id, *, with_states=False):
    rows = db.execute(
        select(
            IdentitySnapshot.id,
            IdentitySnapshot.digest,
            IdentitySnapshot.header_sha256,
            IdentitySnapshot.state,
            IdentitySnapshot.node_count,
            IdentitySnapshot.edge_count,
            IdentitySnapshot.consumer_errors,
            IdentitySnapshot.consumed_retrieval,
            IdentitySnapshot.semantic_completeness,
            IdentitySnapshot.temporal_valid,
        )
        .where(IdentitySnapshot.run_id == run_id)
        .order_by(IdentitySnapshot.id)
        .limit(contract.MAX_SNAPSHOTS + 1)
    ).all()
    if len(rows) > contract.MAX_SNAPSHOTS:
        _stored_invalid()
    digest = contract.fingerprint(
        [
            [
                str(row.id),
                row.digest,
                row.header_sha256,
                row.state,
                row.node_count,
                row.edge_count,
                row.consumer_errors,
                row.consumed_retrieval,
                row.semantic_completeness,
                row.temporal_valid,
            ]
            for row in rows
        ]
    )
    return (digest, [row.state for row in rows]) if with_states else digest


def _snapshot_columns():
    return [
        column for column in IdentitySnapshot.__table__.c if column.name not in {"header", "limitations", "end_record"}
    ] + [
        _bounded_json(IdentitySnapshot.header, 65536).label("header"),
        _bounded_json(IdentitySnapshot.limitations, 16384).label("limitations"),
    ]


def _snapshot(context, snapshot_id, *, details=True):
    row = (
        context.db.execute(
            select(*_snapshot_columns()).where(
                IdentitySnapshot.id == snapshot_id, IdentitySnapshot.run_id == context.run_id
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        fail("IDENTITY_SNAPSHOT_NOT_FOUND", "Identity snapshot not found in this run.", 404)
    value = dict(row)
    value["run_reconciliation_confirmed"] = _run_reconciled(context)
    if details and value["contract"] != contract.CONTRACT:
        fail("IDENTITY_CONTRACT_UNSUPPORTED", "This identity evidence contract is not supported.", 409)
    if details and (not isinstance(value["digest"], str) or not contract.HEX_KEY.fullmatch(value["digest"])):
        fail(
            "IDENTITY_SNAPSHOT_NOT_FINALIZED",
            "This snapshot was not reconciled; its detail pages are unavailable.",
            409,
        )
    _header(value)
    return value


def _header(snapshot):
    if snapshot.get("_header_validated"):
        return snapshot["_validated_header"]
    if snapshot["contract"] != contract.CONTRACT:
        return None
    value = snapshot["header"]
    try:
        if not isinstance(value, dict) or contract.fingerprint(value) != snapshot["header_sha256"]:
            raise ValueError
        # A matching stored hash is integrity bookkeeping, not a validator.
        # Reapply the strict shared contract before exposing restored rows.
        if contract.normalize_header({key: item for key, item in value.items() if key != "root_keys"}) != value:
            raise ValueError
        if (
            value["run_id"] != str(snapshot["run_id"])
            or value["snapshot_id"] != str(snapshot["snapshot_key"])
            or value["provider"] != snapshot["provider"]
        ):
            raise ValueError
        contract.limitations(snapshot["limitations"])
        for field in ["started_at", "as_of", "expires_at"]:
            if contract.timestamp(value[field]) != _utc(snapshot[field]):
                raise ValueError
        snapshot["_header_validated"], snapshot["_validated_header"] = True, value
        return value
    except (ValueError, KeyError, TypeError, OverflowError):
        _stored_invalid()


def _freshness(snapshot, now):
    if not snapshot["temporal_valid"] or _utc(snapshot["as_of"]) > now + contract.MAX_FUTURE_SKEW:
        return "clock_questionable" if snapshot["digest"] else "unknown"
    return "stale" if _utc(snapshot["expires_at"]) <= now else "fresh"


def _run_reconciled(context):
    # Publisher metadata alone cannot certify reconciliation. COMPLETE is a
    # consumer-owned transition; the declared feature forces its final pass.
    # Failed runs can retain useful positives but cannot establish full closure.
    return (
        context.run.status == RunStatus.COMPLETE
        and context.run.identity_declared is True
        and context.run.identity_state in {"complete", "partial"}
    )


def _snapshot_dto(snapshot, now):
    header = _header(snapshot)
    confirmed = snapshot.get("run_reconciliation_confirmed", False)
    state = snapshot["state"] if confirmed else "partial" if snapshot["node_count"] else "failed"
    if snapshot["consumer_errors"] and state == "complete":
        state = "partial"
    limitations = list(snapshot["limitations"]) if header else ["unsupported_identity_contract"]
    if not confirmed:
        limitations.append("run_identity_reconciliation_unconfirmed")
    return {
        "id": str(snapshot["id"]),
        "snapshot_key": str(snapshot["snapshot_key"]),
        "run_id": str(snapshot["run_id"]),
        "contract": snapshot["contract"],
        "supported": header is not None,
        "provider": snapshot["provider"],
        "issuer": header["issuer"] if header else None,
        "scope_kind": header["scope_kind"] if header else "unsupported",
        "root_keys": header["root_keys"] if header else [],
        "provenance": header["provenance"] if header else {},
        "provenance_basis": "project_uploader_assertion",
        "state": state,
        "stored_state": snapshot["state"],
        "run_reconciliation_confirmed": confirmed,
        **{
            field: snapshot[field]
            for field in [
                "declared_retrieval",
                "consumed_retrieval",
                "declared_semantic_completeness",
                "semantic_completeness",
                "node_count",
                "edge_count",
                "consumer_errors",
                "digest",
                "temporal_valid",
            ]
        },
        **{
            field: _utc(snapshot[field]).isoformat() if snapshot[field] is not None else None
            for field in ["started_at", "as_of", "expires_at", "completed_at"]
        },
        "freshness": _freshness(snapshot, now),
        "limitations": list(dict.fromkeys(limitations)),
    }


def _base(context):
    return {
        "schema_version": SCHEMA_VERSION,
        "contract": contract.CONTRACT,
        "project_id": str(context.project_id),
        "run_id": str(context.run_id),
        "run_status": context.run.status.value,
        "limits": dict(_LIMITS),
    }


def _node_columns():
    return [
        IdentitySnapshotNode.identity_key,
        IdentitySnapshotNode.namespace,
        IdentitySnapshotNode.authority,
        IdentitySnapshotNode.native_id,
        IdentitySnapshotNode.kind,
        IdentitySnapshotNode.display_name,
        _bounded_json(IdentitySnapshotNode.payload["issuer"], 1024).label("issuer"),
        _bounded_json(IdentitySnapshotNode.payload["attributes"], 256).label("attributes"),
    ]


def _node_dto(row, snapshot):
    value = dict(row)
    try:
        identity = contract.stable_identity(
            {
                "native_id": value["native_id"],
                "namespace": value["namespace"],
                "authority": value["authority"],
                "issuer": value["issuer"],
            },
            _header(snapshot),
        )
        if identity["identity_key"] != value["identity_key"] or value["kind"] not in contract.KINDS:
            raise ValueError
        value["attributes"] = contract._attributes(value["attributes"])
        value["display_name"] = contract.text(value["display_name"], maximum=256, optional=True)
        return value
    except (ValueError, KeyError, TypeError):
        _stored_invalid()


def _edge_columns():
    return [
        IdentityMembershipEdge.edge_key,
        IdentityMembershipEdge.parent_key,
        IdentityMembershipEdge.member_key,
        IdentityMembershipEdge.semantics,
        _bounded_json(IdentityMembershipEdge.payload["attributes"], 256).label("attributes"),
    ]


def _edge_dto(row):
    value = dict(row)
    try:
        if any(
            not isinstance(value[field], str) or not contract.HEX_KEY.fullmatch(value[field])
            for field in ["edge_key", "parent_key", "member_key"]
        ):
            raise ValueError
        if value["semantics"] not in {"direct_membership", "token_observed"}:
            raise ValueError
        expected = contract.fingerprint({field: value[field] for field in ["parent_key", "member_key", "semantics"]})
        if expected != value["edge_key"]:
            raise ValueError
        value["attributes"] = contract._attributes(value["attributes"])
        if value["semantics"] == "direct_membership" and value["attributes"]:
            raise ValueError
        if value["semantics"] == "token_observed" and set(value["attributes"]) != {"enabled", "deny_only"}:
            raise ValueError
        return value
    except (ValueError, KeyError, TypeError):
        _stored_invalid()


def list_snapshots(context, *, limit, cursor):
    digest, states = _snapshot_set(context.db, context.run_id, with_states=True)
    scope = {**context.scope("snapshots"), "snapshot_set": digest}
    after = _after(cursor, scope)
    stmt = select(*_snapshot_columns()).where(IdentitySnapshot.run_id == context.run_id)
    if after:
        try:
            after_id = uuid.UUID(after)
        except ValueError:
            fail("IDENTITY_CURSOR_INVALID", "This identity page cursor is invalid.")
        stmt = stmt.where(IdentitySnapshot.id > after_id)
    rows = [dict(row) for row in context.db.execute(stmt.order_by(IdentitySnapshot.id).limit(limit + 1)).mappings()]
    more, rows = len(rows) > limit, rows[:limit]
    for row in rows:
        row["run_reconciliation_confirmed"] = _run_reconciled(context)
    next_cursor = _cursor(scope, str(rows[-1]["id"])) if more else None

    def build(now):
        state = context.run.identity_state
        if states:
            state = (
                "complete"
                if all(value == "complete" for value in states)
                and _run_reconciled(context)
                and context.run.identity_state == "complete"
                else "partial"
            )
        else:
            state = (
                "partial"
                if state == "partial"
                else "unknown"
                if (state == "complete" or context.run.identity_declared or context.run.status == RunStatus.FAILED)
                else "not_assessed"
            )
        return {
            **_base(context),
            "coverage_state": state,
            "items": [_snapshot_dto(row, now) for row in rows],
            "next_cursor": next_cursor,
            "truncated": more,
            "limitations": ["identity_snapshot_rows_unavailable"] if not states and state != "not_assessed" else [],
        }

    return context.finish(
        "IDENTITY_SNAPSHOTS_LISTED", build, snapshot_set=digest, metadata={"returned": len(rows), "truncated": more}
    )


def list_nodes(context, snapshot_id, *, limit, cursor, kind):
    snapshot = _snapshot(context, snapshot_id)
    scope = context.scope("nodes", snapshot=snapshot, filters={"kind": kind})
    after = _after(cursor, scope)
    stmt = select(*_node_columns()).where(IdentitySnapshotNode.snapshot_id == snapshot_id)
    if kind:
        stmt = stmt.where(IdentitySnapshotNode.kind == kind)
    if after:
        if not contract.HEX_KEY.fullmatch(after):
            fail("IDENTITY_CURSOR_INVALID", "This identity page cursor is invalid.")
        stmt = stmt.where(IdentitySnapshotNode.identity_key > after)
    rows = list(context.db.execute(stmt.order_by(IdentitySnapshotNode.identity_key).limit(limit + 1)).mappings())
    more, rows = len(rows) > limit, rows[:limit]
    items = [_node_dto(row, snapshot) for row in rows]
    next_cursor = _cursor(scope, rows[-1]["identity_key"]) if more else None
    return context.finish(
        "IDENTITY_SNAPSHOT_NODES_READ",
        lambda now: {
            **_base(context),
            "snapshot": _snapshot_dto(snapshot, now),
            "items": items,
            "next_cursor": next_cursor,
            "truncated": more,
        },
        snapshot=snapshot,
        metadata={"returned": len(items), "kind": kind, "truncated": more},
    )


def list_edges(context, snapshot_id, *, limit, cursor, parent_key, member_key):
    snapshot = _snapshot(context, snapshot_id)
    scope = context.scope("edges", snapshot=snapshot, filters={"parent_key": parent_key, "member_key": member_key})
    after = _after(cursor, scope)
    stmt = select(*_edge_columns()).where(IdentityMembershipEdge.snapshot_id == snapshot_id)
    if parent_key:
        stmt = stmt.where(IdentityMembershipEdge.parent_key == parent_key)
    if member_key:
        stmt = stmt.where(IdentityMembershipEdge.member_key == member_key)
    if after:
        if not contract.HEX_KEY.fullmatch(after):
            fail("IDENTITY_CURSOR_INVALID", "This identity page cursor is invalid.")
        stmt = stmt.where(IdentityMembershipEdge.edge_key > after)
    rows = list(context.db.execute(stmt.order_by(IdentityMembershipEdge.edge_key).limit(limit + 1)).mappings())
    more, rows = len(rows) > limit, rows[:limit]
    items = [_edge_dto(row) for row in rows]
    next_cursor = _cursor(scope, rows[-1]["edge_key"]) if more else None
    return context.finish(
        "IDENTITY_SNAPSHOT_EDGES_READ",
        lambda now: {
            **_base(context),
            "snapshot": _snapshot_dto(snapshot, now),
            "items": items,
            "next_cursor": next_cursor,
            "truncated": more,
        },
        snapshot=snapshot,
        metadata={"returned": len(items), "parent_key": parent_key, "member_key": member_key, "truncated": more},
    )


def _nodes(context, snapshot, keys):
    if not keys:
        return {}
    rows = context.db.execute(
        select(*_node_columns())
        .where(IdentitySnapshotNode.snapshot_id == snapshot["id"], IdentitySnapshotNode.identity_key.in_(sorted(keys)))
        .limit(MAX_EDGES + 1)
    ).mappings()
    return {row["identity_key"]: _node_dto(row, snapshot) for row in rows}


def _reverse_graph(context, snapshot, subject_key):
    """One bounded reachable graph for all requested ACL principals."""
    frontier, seen, edges, reasons = {subject_key}, {subject_key}, [], []
    for _depth in range(contract.MAX_DEPTH):
        context.check()
        remaining = MAX_EDGES - len(edges)
        rows = list(
            context.db.execute(
                select(*_edge_columns())
                .where(
                    IdentityMembershipEdge.snapshot_id == snapshot["id"],
                    IdentityMembershipEdge.member_key.in_(sorted(frontier)),
                )
                .order_by(IdentityMembershipEdge.edge_key)
                .limit(remaining + 1)
            ).mappings()
        )
        if len(rows) > remaining:
            reasons.append("membership_edge_limit_reached")
        batch = [_edge_dto(row) for row in rows[:remaining]]
        edges.extend(batch)
        new = {edge["parent_key"] for edge in batch} - seen
        seen.update(new)
        if reasons or not new:
            return edges, reasons
        frontier = new
    # A boundary node with no further parent does not itself imply truncation.
    context.check()
    beyond = context.db.execute(
        select(IdentityMembershipEdge.edge_key)
        .where(
            IdentityMembershipEdge.snapshot_id == snapshot["id"],
            IdentityMembershipEdge.member_key.in_(sorted(frontier)),
        )
        .limit(1)
    ).first()
    if beyond:
        reasons.append("membership_depth_limit_reached")
    return edges, reasons


def _find_paths(edges, subject_key, group_key, *, maximum=MAX_PATHS, budget=None):
    parents = defaultdict(list)
    for edge in edges:
        parents[edge["member_key"]].append(edge)
    pending = deque([([subject_key], [])])
    paths, reasons = [], []
    budget = budget if budget is not None else [MAX_ANALYSIS_STATES]
    while pending and budget[0] > 0:
        keys, route = pending.popleft()
        budget[0] -= 1
        if len(route) >= contract.MAX_DEPTH:
            if parents.get(keys[-1]):
                reasons.append("membership_depth_limit_reached")
            continue
        for edge in parents.get(keys[-1], []):
            parent = edge["parent_key"]
            cyclic = parent in keys
            if cyclic:
                reasons.append("membership_cycle_observed")
            # Equality at the initial zero-edge path is not membership. Only
            # an actual stored edge, including an explicit self-edge, qualifies.
            if parent == group_key:
                paths.append({"identity_keys": [*keys, parent], "edge_keys": [*route, edge["edge_key"]]})
                if len(paths) >= maximum:
                    return paths, list(dict.fromkeys([*reasons, "membership_path_limit_reached"]))
            elif not cyclic:
                if len(pending) >= MAX_ANALYSIS_STATES:
                    reasons.append("membership_frontier_limit_reached")
                    continue
                pending.append(([*keys, parent], [*route, edge["edge_key"]]))
    if pending:
        reasons.append("membership_analysis_state_limit_reached")
    return paths, list(dict.fromkeys(reasons))


def _paths_dto(paths, nodes, edges):
    edge_map = {edge["edge_key"]: edge for edge in edges}
    output = []
    for path in paths:
        if any(key not in nodes for key in path["identity_keys"]):
            _stored_invalid()
        path_nodes = [nodes[key] for key in path["identity_keys"]]
        path_edges = [edge_map[key] for key in path["edge_keys"]]
        restricted = any(
            value["attributes"].get("deny_only") is True or value["attributes"].get("enabled") is False
            for value in [*path_nodes, *path_edges]
        )
        output.append(
            {
                **path,
                "nodes": path_nodes,
                "edges": path_edges,
                "token_attributes_restrict_allow": restricted,
                "historical_observation_only": True,
            }
        )
    return output


def _absence_state(snapshot, paths, reasons, group_key, now):
    if paths:
        return "observed_path"
    header = _header(snapshot)
    complete_scope = (
        snapshot.get("run_reconciliation_confirmed") is True
        and snapshot["state"] == "complete"
        and snapshot["consumed_retrieval"] == "complete"
        and snapshot["semantic_completeness"] == "reported_complete"
        and not snapshot["consumer_errors"]
        and not snapshot["limitations"]
        and not reasons
        and _freshness(snapshot, now) == "fresh"
        and group_key in header["root_keys"]
    )
    return "not_observed" if complete_scope else "unknown"


def membership_paths(context, snapshot_id, *, subject_key, group_key):
    snapshot = _snapshot(context, snapshot_id)
    endpoints = _nodes(context, snapshot, {subject_key, group_key})
    if subject_key not in endpoints or group_key not in endpoints:
        fail("IDENTITY_NODE_NOT_FOUND", "Identity not found in this snapshot.", 404)
    if endpoints[group_key]["kind"] != "group":
        fail("IDENTITY_GROUP_REQUIRED", "Select a group identity for the membership target.")
    edges, reasons = _reverse_graph(context, snapshot, subject_key)
    analysis_budget = [MAX_ANALYSIS_STATES]
    paths, path_reasons = _find_paths(edges, subject_key, group_key, budget=analysis_budget)
    reasons = list(dict.fromkeys([*reasons, *path_reasons]))
    path_nodes = _nodes(context, snapshot, {key for path in paths for key in path["identity_keys"]})
    output_paths = _paths_dto(paths, path_nodes, edges)

    def build(now):
        meta = _snapshot_dto(snapshot, now)
        limitations = list(
            dict.fromkeys([*meta["limitations"], *reasons, "membership_observation_is_not_current_authorization"])
        )
        if _freshness(snapshot, now) != "fresh":
            limitations.append("membership_snapshot_not_fresh")
        if group_key not in _header(snapshot)["root_keys"]:
            limitations.append("group_outside_declared_roots")
        return {
            **_base(context),
            "snapshot": meta,
            "subject_key": subject_key,
            "group_key": group_key,
            "state": _absence_state(snapshot, paths, reasons, group_key, now),
            "paths": output_paths,
            "visited_edges": len(edges),
            "analysis_states": MAX_ANALYSIS_STATES - analysis_budget[0],
            "truncated": bool(reasons),
            "limitations": list(dict.fromkeys(limitations)),
            "effective_decision": "unknown",
            "historical_observation_only": True,
        }

    return context.finish(
        "IDENTITY_MEMBERSHIP_PATHS_READ",
        build,
        snapshot=snapshot,
        metadata={
            "subject_key": subject_key,
            "group_key": group_key,
            "paths": len(paths),
            "visited_edges": len(edges),
            "truncated": bool(reasons),
        },
    )


def _resource(context, resource_id):
    row = context.db.execute(
        select(
            Resource.id,
            Resource.name,
            Resource.provider,
            Resource.resource_type,
            Resource.endpoint_id,
            _bounded_text(Resource.provider_metadata["tenant_id"].astext, 36).label("tenant_id"),
            _bounded_text(Resource.provider_metadata["graph_cloud"].astext, 16).label("cloud"),
        ).where(Resource.id == resource_id, Resource.run_id == context.run_id)
    ).one_or_none()
    if row is None:
        fail("IDENTITY_RESOURCE_NOT_FOUND", "Resource not found in this run.", 404)
    endpoint = context.db.execute(
        select(
            Endpoint.provider,
            _bounded_text(Endpoint.provider_metadata["identity_source"].astext, 80).label("identity_source"),
            _bounded_text(Endpoint.provider_metadata["identity_strength"].astext, 20).label("identity_strength"),
            _bounded_text(Endpoint.provider_metadata["server_guid"].astext, 32).label("server_guid"),
            _bounded_text(Endpoint.provider_metadata["provider_endpoint_id"].astext, 128).label("provider_endpoint_id"),
        ).where(Endpoint.id == row.endpoint_id, Endpoint.run_id == context.run_id)
    ).one_or_none()
    return row, endpoint


def _graph_scope(context, snapshot, resource):
    issuer = _header(snapshot)["issuer"]
    try:
        tenant = contract.identifier(context.run.tenant_id)
        clouds = [value for value in [context.run.cloud, context.run.scope_cloud] if value is not None]
        if not clouds or any(value not in contract.CLOUDS or value != issuer["cloud"] for value in clouds):
            return False
        if tenant != issuer["id"]:
            return False
        if resource.tenant_id is not None and contract.identifier(resource.tenant_id) != tenant:
            return False
        if resource.cloud is not None and resource.cloud != issuer["cloud"]:
            return False
        return True
    except (ValueError, TypeError):
        return False


def _principal_binding(principal, node, snapshot, endpoint, context):
    """Reviewed legacy mapping, with no display/login/email alias inference."""
    if principal.identifier_namespace != node["namespace"] or principal.native_id != node["native_id"]:
        return None
    if principal.kind not in {"unknown", node["kind"]} and not (
        principal.provider == "smb" and principal.kind == "well_known"
    ):
        return None
    issuer = node["issuer"]
    header = _header(snapshot)
    if snapshot["provider"] == "entra_id":
        if principal.provider != "sharepoint":
            return None
        legacy = "entra_id:v1:" + contract.fingerprint({"tenant_id": context.run.tenant_id, "site_id": None})
        if principal.authority not in {node["authority"], legacy}:
            return None
        return (
            "exact_canonical_identity"
            if principal.authority == node["authority"]
            else "exact_legacy_entra_run_tenant_cloud"
        )
    if principal.provider != "smb" or header["scope_kind"] == "windows_token":
        return None
    if principal.authority not in {node["authority"], "windows_sid"}:
        return None
    if issuer["namespace"] == "windows_domain_sid":
        if not node["native_id"].startswith(issuer["id"] + "-"):
            return None
        return "explicit_directory_domain_sid"
    if issuer["namespace"] != "windows_server_guid" or endpoint is None:
        return None
    guid = endpoint.server_guid
    if (
        endpoint.identity_source != "server_guid"
        or endpoint.identity_strength != "strong"
        or not isinstance(guid, str)
        or len(guid) != 32
        or any(char not in "0123456789abcdef" for char in guid)
    ):
        return None
    # The producer's UUID syntax represents the raw wire-order bytes. Never
    # reinterpret it with Windows' little-endian display GUID conversion.
    if uuid.UUID(issuer["id"]).hex != guid:
        return None
    expected_endpoint = "smb-server-guid:v1:" + hashlib.sha256(guid.encode()).hexdigest()
    if endpoint.provider_endpoint_id is not None and endpoint.provider_endpoint_id != expected_endpoint:
        return None
    return "exact_directory_server_guid_and_sid"


def _rights(value):
    if (
        not isinstance(value, list)
        or len(value) > 32
        or any(not isinstance(item, str) or len(item) > 128 for item in value)
    ):
        return [], True
    return value, False


def explain_resource(context, resource_id, snapshot_id, *, subject_key):
    snapshot = _snapshot(context, snapshot_id)
    subject = _nodes(context, snapshot, {subject_key}).get(subject_key)
    if subject is None:
        fail("IDENTITY_NODE_NOT_FOUND", "Identity not found in this snapshot.", 404)
    resource, endpoint = _resource(context, resource_id)
    resource_type = resource.resource_type.value
    provider = resource.provider or {"smb_share": "smb", "nfs_share": "nfs", "sharepoint_library": "sharepoint"}.get(
        resource_type
    )
    reasons = []
    expected_provider = "sharepoint" if snapshot["provider"] == "entra_id" else "smb"
    eligible = provider == expected_provider
    if not eligible:
        reasons.append("identity_snapshot_provider_does_not_match_resource")
    if endpoint is None or endpoint.provider not in {None, provider}:
        eligible = False
        reasons.append("resource_endpoint_scope_unavailable")
    if snapshot["provider"] == "entra_id" and not _graph_scope(context, snapshot, resource):
        eligible = False
        reasons.append("run_resource_tenant_or_cloud_scope_not_exact")
    if _header(snapshot)["scope_kind"] == "windows_token":
        eligible = False
        reasons.append("local_process_token_cannot_bind_remote_smb_principals")

    assessment_ids = list(
        context.db.scalars(
            select(PermissionAssessment.id)
            .where(
                PermissionAssessment.run_id == context.run_id,
                PermissionAssessment.resource_id == resource_id,
                PermissionAssessment.item_id.is_(None),
            )
            .order_by(PermissionAssessment.id)
            .limit(MAX_PRINCIPALS + 1)
        )
    )
    assessments_truncated = len(assessment_ids) > MAX_PRINCIPALS
    assessment_ids = assessment_ids[:MAX_PRINCIPALS]
    if assessments_truncated:
        reasons.append("permission_assessment_limit_reached")
    principals = list(
        context.db.execute(
            select(
                PermissionPrincipal.id,
                PermissionPrincipal.provider,
                PermissionPrincipal.identifier_namespace,
                PermissionPrincipal.authority,
                PermissionPrincipal.native_id,
                PermissionPrincipal.kind,
            )
            .join(PermissionEntry, PermissionEntry.principal_id == PermissionPrincipal.id)
            .where(
                PermissionPrincipal.run_id == context.run_id,
                PermissionEntry.run_id == context.run_id,
                PermissionEntry.assessment_id.in_(assessment_ids),
            )
            .distinct()
            .order_by(PermissionPrincipal.id)
            .limit(MAX_PRINCIPALS + 1)
        ).all()
    )
    principals_truncated = len(principals) > MAX_PRINCIPALS
    principals = principals[:MAX_PRINCIPALS]
    if principals_truncated:
        reasons.append("acl_principal_limit_reached")

    candidates = []
    if eligible and principals:
        candidate_rows = list(
            context.db.execute(
                select(*_node_columns())
                .where(
                    IdentitySnapshotNode.snapshot_id == snapshot_id,
                    IdentitySnapshotNode.native_id.in_(sorted({row.native_id for row in principals})),
                )
                .order_by(IdentitySnapshotNode.identity_key)
                .limit(MAX_EDGES + 1)
            ).mappings()
        )
        if len(candidate_rows) > MAX_EDGES:
            eligible = False
            reasons.append("identity_binding_candidate_limit_reached")
        else:
            candidates = [_node_dto(row, snapshot) for row in candidate_rows]
    bindings = []
    edges, graph_reasons = _reverse_graph(context, snapshot, subject_key) if eligible else ([], [])
    reasons.extend(graph_reasons)
    paths = []
    analysis_budget = [MAX_ANALYSIS_STATES]
    for principal in principals:
        context.check()
        matches = [
            (node, basis)
            for node in candidates
            if (basis := _principal_binding(principal, node, snapshot, endpoint, context)) is not None
        ]
        if len(matches) > 1:
            reasons.append("ambiguous_legacy_principal_binding")
            continue
        if not matches:
            continue
        node, basis = matches[0]
        path_indices = []
        direct = node["identity_key"] == subject_key
        if not direct:
            if node["kind"] != "group":
                continue
            remaining = MAX_PATHS - len(paths)
            if remaining <= 0:
                reasons.append("membership_path_limit_reached")
                continue
            found, found_reasons = _find_paths(
                edges, subject_key, node["identity_key"], maximum=remaining, budget=analysis_budget
            )
            reasons.extend(found_reasons)
            path_indices = list(range(len(paths), len(paths) + len(found)))
            paths.extend(found)
            if not found:
                continue
        bindings.append(
            {
                "principal_id": principal.id,
                "identity_key": node["identity_key"],
                "basis": basis,
                "native_id": node["native_id"],
                "namespace": node["namespace"],
                "authority": node["authority"],
                "display_name": node["display_name"],
                "direct_subject_identity": direct,
                "path_indices": path_indices,
            }
        )

    binding_ids = [row["principal_id"] for row in bindings]
    entry_rows = (
        list(
            context.db.execute(
                select(
                    PermissionEntry.id,
                    PermissionEntry.assessment_id,
                    PermissionEntry.principal_id,
                    PermissionEntry.entry_key,
                    PermissionEntry.entry_kind,
                    PermissionEntry.entry_effect,
                    PermissionEntry.inherited_state,
                    PermissionEntry.expiration_at,
                    PermissionEntry.evidence_hash,
                    _bounded_json(PermissionEntry.normalized_rights, 8192).label("rights"),
                )
                .where(
                    PermissionEntry.run_id == context.run_id,
                    PermissionEntry.assessment_id.in_(assessment_ids),
                    PermissionEntry.principal_id.in_(binding_ids),
                )
                .order_by(PermissionEntry.id)
                .limit(MAX_ENTRIES + 1)
            ).mappings()
        )
        if binding_ids
        else []
    )
    entries_truncated = len(entry_rows) > MAX_ENTRIES
    entries, entry_bytes = [], 0
    for row in entry_rows[:MAX_ENTRIES]:
        rights, omitted = _rights(row["rights"])
        entry = {
            field: row[field]
            for field in [
                "id",
                "assessment_id",
                "principal_id",
                "entry_key",
                "entry_kind",
                "entry_effect",
                "inherited_state",
                "evidence_hash",
            ]
        }
        entry.update(
            normalized_rights=rights,
            rights_truncated=omitted,
            expiration_at=_utc(row["expiration_at"]).isoformat() if row["expiration_at"] else None,
        )
        size = len(contract.canonical(entry))
        if entry_bytes + size > 384 * 1024:
            entries_truncated = True
            break
        entries.append(entry)
        entry_bytes += size
    if entries_truncated:
        reasons.append("matching_permission_entry_limit_reached")
    if any(entry["rights_truncated"] for entry in entries):
        reasons.append("permission_rights_projection_omitted")
    if not bindings:
        reasons.append("no_exact_observed_principal_binding")
    path_nodes = _nodes(context, snapshot, {key for path in paths for key in path["identity_keys"]})
    output_paths = _paths_dto(paths, path_nodes, edges)

    def build(now):
        meta = _snapshot_dto(snapshot, now)
        limitations = [
            *meta["limitations"],
            *reasons,
            "membership_observation_is_not_current_authorization",
            "direct_permission_entries_do_not_compute_effective_access",
            "inheritance_share_acl_conditions_privileges_and_restricted_tokens_not_evaluated",
        ]
        if _freshness(snapshot, now) != "fresh":
            limitations.append("membership_snapshot_not_fresh")
        return {
            **_base(context),
            "snapshot": meta,
            "subject": subject,
            "resource": {
                "id": resource.id,
                "name": resource.name,
                "provider": provider,
                "endpoint_id": resource.endpoint_id,
            },
            "bindings": bindings,
            "paths": output_paths,
            "direct_entries": entries,
            "visited_edges": len(edges),
            "analysis_states": MAX_ANALYSIS_STATES - analysis_budget[0],
            "observed_acl_principals": len(principals),
            "assessments_truncated": assessments_truncated,
            "principals_truncated": principals_truncated,
            "entries_truncated": entries_truncated,
            "truncated": bool(reasons and any("limit_reached" in reason or "omitted" in reason for reason in reasons)),
            "limitations": list(dict.fromkeys(limitations)),
            "effective_decision": "unknown",
            "historical_observation_only": True,
        }

    return context.finish(
        "RESOURCE_IDENTITY_EXPLANATION_READ",
        build,
        snapshot=snapshot,
        metadata={
            "resource_id": resource_id,
            "subject_key": subject_key,
            "bindings": len(bindings),
            "entries": len(entries),
            "visited_edges": len(edges),
            "entries_truncated": entries_truncated,
        },
    )
