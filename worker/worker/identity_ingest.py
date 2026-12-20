"""Bounded, replay-safe identity evidence storage inside the ingest transaction."""

import uuid
from collections import defaultdict, deque
from datetime import UTC, datetime

from psycopg.types.json import Jsonb

from . import identity_contract as contract

ERROR_CODE = "IDENTITY_EVIDENCE_INVALID"


def snapshot_identifier(run_id, snapshot_key):
    return uuid.uuid5(uuid.NAMESPACE_URL, f"share-sentinel:{run_id}:identity:{snapshot_key}")


def validate_envelope(record):
    if not isinstance(record, dict) or not isinstance(record.get("type"), str):
        raise ValueError("identity_record_type_invalid")
    kind = record.get("type")
    if kind == "identity_snapshot":
        contract.normalize_header(record)
    elif kind in contract.RECORD_TYPES:
        contract._base(record, kind)
    else:
        raise ValueError("identity_record_type_invalid")


def _snapshot(connection, run_id, snapshot_key):
    row = connection.execute(
        """SELECT id,header,header_sha256,state,node_count,edge_count,end_record,consumer_errors
           FROM identity_snapshots WHERE run_id=%s AND snapshot_key=%s FOR UPDATE""",
        (run_id, snapshot_key),
    ).fetchone()
    if row is None:
        raise ValueError("identity_snapshot_header_required")
    return dict(
        zip(
            ["id", "header", "header_sha256", "state", "node_count", "edge_count", "end_record", "consumer_errors"],
            row,
            strict=True,
        )
    )


def consume_record(connection, run_id, record):
    """No commits: caller's line-offset checkpoint owns the same transaction."""
    validate_envelope(record)
    if contract.identifier(str(run_id)) != record["run_id"]:
        raise ValueError("identity_record_run_mismatch")
    snapshot_key = contract.identifier(record["snapshot_id"])
    with connection.transaction():
        if record["type"] == "identity_snapshot":
            header = contract.normalize_header(record)
            # Run-row lock fences the4-snapshot cardinality even without the
            # worker's stronger per-run session advisory lock.
            if connection.execute("SELECT id FROM scan_runs WHERE id=%s FOR UPDATE", (run_id,)).fetchone() is None:
                raise ValueError("identity_run_unavailable")
            existing = connection.execute(
                "SELECT header_sha256 FROM identity_snapshots WHERE run_id=%s AND snapshot_key=%s",
                (run_id, snapshot_key),
            ).fetchone()
            digest = contract.fingerprint(header)
            if existing:
                if existing[0] != digest:
                    raise ValueError("identity_snapshot_header_conflict")
                return
            count = connection.execute("SELECT count(*) FROM identity_snapshots WHERE run_id=%s", (run_id,)).fetchone()[
                0
            ]
            if count >= contract.MAX_SNAPSHOTS:
                raise ValueError("identity_snapshot_run_limit")
            connection.execute(
                """INSERT INTO identity_snapshots(id,run_id,snapshot_key,contract,provider,header,header_sha256,started_at,as_of,expires_at,limitations)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    snapshot_identifier(run_id, snapshot_key),
                    run_id,
                    snapshot_key,
                    contract.CONTRACT,
                    header["provider"],
                    Jsonb(header),
                    digest,
                    contract.timestamp(header["started_at"]),
                    contract.timestamp(header["as_of"]),
                    contract.timestamp(header["expires_at"]),
                    Jsonb(header["limitations"]),
                ),
            )
            return
        snapshot = _snapshot(connection, run_id, snapshot_key)
        if record["type"] == "identity_node":
            value = contract.normalize_node(record, snapshot["header"])
            old = connection.execute(
                "SELECT payload FROM identity_snapshot_nodes WHERE snapshot_id=%s AND identity_key=%s",
                (snapshot["id"], value["identity_key"]),
            ).fetchone()
            if old:
                if old[0] != value:
                    raise ValueError("identity_node_conflict")
                return
            if snapshot["state"] != "collecting" or snapshot["node_count"] >= contract.MAX_NODES:
                raise ValueError("identity_node_after_end_or_limit")
            connection.execute(
                """INSERT INTO identity_snapshot_nodes(snapshot_id,identity_key,namespace,authority,native_id,kind,display_name,payload)
                   VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    snapshot["id"],
                    value["identity_key"],
                    value["namespace"],
                    value["authority"],
                    value["native_id"],
                    value["kind"],
                    value["display_name"],
                    Jsonb(value),
                ),
            )
            connection.execute("UPDATE identity_snapshots SET node_count=node_count+1 WHERE id=%s", (snapshot["id"],))
        elif record["type"] == "membership_edge":
            value = contract.normalize_edge(record, snapshot["header"])
            old = connection.execute(
                "SELECT payload FROM identity_membership_edges WHERE snapshot_id=%s AND edge_key=%s",
                (snapshot["id"], value["edge_key"]),
            ).fetchone()
            if old:
                if old[0] != value:
                    raise ValueError("identity_membership_conflict")
                return
            if snapshot["state"] != "collecting" or snapshot["edge_count"] >= contract.MAX_EDGES:
                raise ValueError("identity_membership_after_end_or_limit")
            nodes = dict(
                connection.execute(
                    "SELECT identity_key,payload FROM identity_snapshot_nodes WHERE snapshot_id=%s AND identity_key=ANY(%s)",
                    (snapshot["id"], list({value["parent_key"], value["member_key"]})),
                ).fetchall()
            )
            parent = nodes.get(value["parent_key"])
            if parent is None or value["member_key"] not in nodes or parent["kind"] != "group":
                raise ValueError("identity_membership_nodes_required")
            if value["semantics"] == "token_observed" and parent["attributes"] != value["attributes"]:
                raise ValueError("identity_token_attributes_mismatch")
            connection.execute(
                """INSERT INTO identity_membership_edges(snapshot_id,edge_key,parent_key,member_key,semantics,payload)
                   VALUES(%s,%s,%s,%s,%s,%s)""",
                (
                    snapshot["id"],
                    value["edge_key"],
                    value["parent_key"],
                    value["member_key"],
                    value["semantics"],
                    Jsonb(value),
                ),
            )
            connection.execute("UPDATE identity_snapshots SET edge_count=edge_count+1 WHERE id=%s", (snapshot["id"],))
        else:
            value = contract.normalize_end(record, snapshot["header"])
            if snapshot["end_record"]:
                if snapshot["end_record"] != value:
                    raise ValueError("identity_snapshot_end_conflict")
                return
            connection.execute(
                "UPDATE identity_snapshots SET end_record=%s WHERE id=%s", (Jsonb(value), snapshot["id"])
            )
            finalize_snapshot(connection, snapshot["id"], now=datetime.now(UTC))


def note_record_error(connection, run_id, record):
    """Best-effort association; run reconciliation also catches unbound errors."""
    try:
        snapshot_key = contract.identifier(record.get("snapshot_id"))
    except (ValueError, AttributeError):
        return
    connection.execute(
        "UPDATE identity_snapshots SET consumer_errors=consumer_errors+1 WHERE run_id=%s AND snapshot_key=%s",
        (run_id, snapshot_key),
    )


def has_record_errors(connection, run_id):
    """Include undeclared/rejected evidence, including already checkpointed errors."""
    return connection.execute(
        "SELECT EXISTS(SELECT 1 FROM ingest_errors WHERE run_id=%s AND code=%s)", (run_id, ERROR_CODE)
    ).fetchone()[0]


def _graph_limitations(nodes, edges):
    indegree, children, depth = {row["identity_key"]: 0 for row in nodes}, defaultdict(list), defaultdict(int)
    for edge in edges:
        children[edge["parent_key"]].append(edge["member_key"])
        indegree[edge["member_key"]] += 1
    ready = deque(key for key, count in indegree.items() if not count)
    visited = 0
    while ready:
        key = ready.popleft()
        visited += 1
        for member in children[key]:
            depth[member] = max(depth[member], depth[key] + 1)
            indegree[member] -= 1
            if not indegree[member]:
                ready.append(member)
    result = []
    if visited != len(nodes):
        result.append("membership_cycle_observed")
    if max(depth.values(), default=0) > contract.MAX_DEPTH:
        result.append("membership_depth_exceeds_analysis_limit")
    return result


def finalize_snapshot(connection, snapshot_id, *, now, run_record_errors=0):
    row = connection.execute(
        "SELECT header,end_record,node_count,edge_count,consumer_errors FROM identity_snapshots WHERE id=%s FOR UPDATE",
        (snapshot_id,),
    ).fetchone()
    header, end, node_count, edge_count, errors = row
    nodes = [
        value[0]
        for value in connection.execute(
            "SELECT payload FROM identity_snapshot_nodes WHERE snapshot_id=%s ORDER BY identity_key LIMIT 5001",
            (snapshot_id,),
        )
    ]
    edges = [
        value[0]
        for value in connection.execute(
            "SELECT payload FROM identity_membership_edges WHERE snapshot_id=%s ORDER BY edge_key LIMIT 10001",
            (snapshot_id,),
        )
    ]
    publisher_reasons = list(header["limitations"])
    reasons = []
    if end:
        publisher_reasons.extend(end["limitations"])
    else:
        reasons.append("identity_snapshot_end_missing")
    counts_valid = bool(
        end and end["node_count"] == node_count == len(nodes) and end["edge_count"] == edge_count == len(edges)
    )
    if not counts_valid:
        reasons.append("identity_declared_and_consumed_counts_differ")
    present_keys = {value["identity_key"] for value in nodes}
    if not set(header["root_keys"]) <= present_keys:
        reasons.append("identity_scope_roots_missing")
        counts_valid = False
    kinds = {value["identity_key"]: value["kind"] for value in nodes}
    expected_root_kind = "user" if header["scope_kind"] == "windows_token" else "group"
    if any(kinds.get(key) != expected_root_kind for key in header["root_keys"]):
        reasons.append("identity_scope_root_kind_mismatch")
        counts_valid = False
    if any(value["kind"] == "unknown" for value in nodes):
        reasons.append("unknown_identity_kind")
    graph_limits = _graph_limitations(nodes, edges)
    reasons.extend(graph_limits)
    temporal_valid = bool(
        end
        and max(contract.timestamp(header[name]) for name in ["started_at", "as_of"]) <= now + contract.MAX_FUTURE_SKEW
        and contract.timestamp(end["completed_at"]) <= now + contract.MAX_FUTURE_SKEW
    )
    if not temporal_valid:
        reasons.append("identity_provenance_clock_questionable")
    semantic = end["semantic_completeness"] if end else "unknown"
    if header["provider"] == "entra_id":
        semantic = "partial"
        reasons.extend(["graph_v1_service_principal_membership_omission", "caller_dependent_membership_visibility"])
    if header["scope_kind"] == "windows_token":
        semantic = "partial"
        reasons.extend(
            ["local_process_token_is_not_remote_smb_token", "privileges_restricted_token_and_share_acl_not_evaluated"]
        )
    if graph_limits or not temporal_valid or any(value["kind"] == "unknown" for value in nodes):
        semantic = "partial"
    if errors or run_record_errors:
        reasons.append("consumer_identity_record_errors")
    complete = bool(
        counts_valid
        and temporal_valid
        and not errors
        and not run_record_errors
        and end["retrieval_state"] == "complete"
        and not end["omitted_count"]
    )
    consumed = "complete" if complete else "partial" if nodes else "failed"
    state = "complete" if complete and semantic == "reported_complete" else "partial" if nodes else "failed"
    if end and end["retrieval_state"] == "failed":
        consumed, state = "failed", "failed"
    elif end and end["retrieval_state"] == "not_assessed":
        consumed = "not_assessed"
    payload = {"header": header, "nodes": nodes, "edges": edges, "end": end}
    digest = contract.fingerprint(payload)
    combined_reasons = list(dict.fromkeys([*reasons, *publisher_reasons]))
    if len(combined_reasons) > 64:
        combined_reasons = combined_reasons[:63] + ["identity_limitation_list_truncated"]
    connection.execute(
        """UPDATE identity_snapshots SET state=%s,declared_retrieval=%s,consumed_retrieval=%s,
           declared_semantic_completeness=%s,semantic_completeness=%s,completed_at=%s,temporal_valid=%s,
           digest=%s,limitations=%s WHERE id=%s""",
        (
            state,
            end["retrieval_state"] if end else "not_assessed",
            consumed,
            end["semantic_completeness"] if end else "unknown",
            semantic,
            contract.timestamp(end["completed_at"]) if end else None,
            temporal_valid,
            digest,
            Jsonb(combined_reasons),
            snapshot_id,
        ),
    )


def reconcile_run(connection, run_id):
    rows = connection.execute(
        "SELECT id FROM identity_snapshots WHERE run_id=%s ORDER BY id LIMIT 5", (run_id,)
    ).fetchall()
    errors = connection.execute(
        "SELECT count(*) FROM ingest_errors WHERE run_id=%s AND code=%s", (run_id, ERROR_CODE)
    ).fetchone()[0]
    for row in rows:
        finalize_snapshot(connection, row[0], now=datetime.now(UTC), run_record_errors=errors)
    states = connection.execute(
        "SELECT state,node_count,edge_count FROM identity_snapshots WHERE run_id=%s ORDER BY id LIMIT 5", (run_id,)
    ).fetchall()
    return {
        "contract": contract.CONTRACT,
        "snapshots": len(states),
        "nodes": sum(row[1] for row in states),
        "edges": sum(row[2] for row in states),
        "record_error_diagnostics": errors,
        "state": "partial"
        if errors or any(row[0] != "complete" for row in states)
        else "complete"
        if states
        else "not_assessed",
    }
