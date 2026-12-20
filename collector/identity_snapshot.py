"""Bounded identity artifact builder/import. No directory/network privileges."""

import hashlib
import json
import os
import stat
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import identity_contract as contract

MAX_IMPORT_BYTES = 16777216


class SnapshotBuilder:
    def __init__(
        self,
        *,
        run_id,
        provider,
        issuer,
        roots,
        scope_kind,
        provenance,
        expiry_hours=24,
        now=None,
        snapshot_id=None,
        max_nodes=contract.MAX_NODES,
        max_edges=contract.MAX_EDGES,
    ):
        if not isinstance(expiry_hours, int) or isinstance(expiry_hours, bool) or not 1 <= expiry_hours <= 168:
            raise ValueError("identity_expiry_hours_invalid")
        if not 1 <= max_nodes <= contract.MAX_NODES or not 1 <= max_edges <= contract.MAX_EDGES:
            raise ValueError("identity_builder_limit_invalid")
        now = now or datetime.now(UTC)
        self.header = {
            "type": "identity_snapshot",
            "contract": contract.CONTRACT,
            "run_id": contract.identifier(run_id),
            "snapshot_id": str(snapshot_id or uuid.uuid4()),
            "provider": provider,
            "issuer": issuer,
            "scope_kind": scope_kind,
            "roots": roots,
            "started_at": now.isoformat(),
            "as_of": now.isoformat(),
            "expires_at": (now + timedelta(hours=expiry_hours)).isoformat(),
            "provenance": provenance,
        }
        self.normalized_header = contract.normalize_header(self.header)
        self.max_nodes, self.max_edges = max_nodes, max_edges
        self.nodes, self.edges = {}, {}

    def _base(self, kind):
        return {
            "type": kind,
            "contract": contract.CONTRACT,
            "run_id": self.header["run_id"],
            "snapshot_id": self.header["snapshot_id"],
        }

    def add_node(self, identity, kind, *, display_name=None, attributes=None):
        record = {
            **self._base("identity_node"),
            "identity": identity,
            "kind": kind,
            "display_name": display_name,
            "attributes": attributes or {},
        }
        normalized = contract.normalize_node(record, self.normalized_header)
        key = normalized["identity_key"]
        old = self.nodes.get(key)
        if old is not None:
            if contract.normalize_node(old, self.normalized_header) != normalized:
                raise ValueError("identity_conflicting_node")
            return key
        if len(self.nodes) >= self.max_nodes:
            raise ValueError("identity_node_limit")
        self.nodes[key] = record
        return key

    def add_edge(self, parent_key, member_key, *, attributes=None):
        if parent_key not in self.nodes or member_key not in self.nodes or self.nodes[parent_key]["kind"] != "group":
            raise ValueError("identity_edge_nodes_required")
        record = {
            **self._base("membership_edge"),
            "parent_key": parent_key,
            "member_key": member_key,
            "semantics": "token_observed" if self.header["scope_kind"] == "windows_token" else "direct_membership",
            "attributes": attributes or {},
        }
        normalized = contract.normalize_edge(record, self.normalized_header)
        key = normalized["edge_key"]
        if key in self.edges:
            if self.edges[key] != record:
                raise ValueError("identity_conflicting_edge")
            return
        if len(self.edges) >= self.max_edges:
            raise ValueError("identity_edge_limit")
        self.edges[key] = record

    def finish(self, *, retrieval_state, semantic_completeness="partial", limitations=(), omitted_count=0, now=None):
        self.normalized_header = contract.normalize_header(self.header)
        end = {
            **self._base("identity_snapshot_end"),
            "completed_at": (now or datetime.now(UTC)).isoformat(),
            "node_count": len(self.nodes),
            "edge_count": len(self.edges),
            "retrieval_state": retrieval_state,
            "semantic_completeness": semantic_completeness,
            "limitations": list(limitations),
            "omitted_count": omitted_count,
        }
        contract.normalize_end(end, self.normalized_header)
        return {
            "contract": contract.CONTRACT,
            "header": self.header,
            "nodes": [self.nodes[key] for key in sorted(self.nodes)],
            "edges": [self.edges[key] for key in sorted(self.edges)],
            "end": end,
        }


def bundle_records(bundle):
    return [bundle["header"], *bundle["nodes"], *bundle["edges"], bundle["end"]]


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("identity_import_duplicate_json_key")
        result[key] = value
    return result


def load_bundle(path, *, run_id):
    if Path(path).absolute().resolve() != Path(path).absolute():
        raise ValueError("identity_import_link_rejected")
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_IMPORT_BYTES:
            raise ValueError("identity_import_regular_file_or_size_required")
        raw = stream.read(MAX_IMPORT_BYTES + 1)
    if len(raw) > MAX_IMPORT_BYTES:
        raise ValueError("identity_import_size_limit")
    try:
        bundle = json.loads(raw, object_pairs_hook=_unique_pairs)
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("identity_import_json_invalid") from exc
    contract._keys(bundle, {"contract", "header", "nodes", "edges", "end"})
    if (
        bundle["contract"] != contract.CONTRACT
        or not isinstance(bundle["nodes"], list)
        or not isinstance(bundle["edges"], list)
    ):
        raise ValueError("identity_import_contract_invalid")
    if len(bundle["nodes"]) > contract.MAX_NODES or len(bundle["edges"]) > contract.MAX_EDGES:
        raise ValueError("identity_import_count_limit")
    original = contract.normalize_header(bundle["header"])
    if original["provider"] != "windows_sid":
        raise ValueError("identity_import_requires_windows_sid_provider")
    nodes, edges = {}, {}
    for record in bundle["nodes"]:
        value = contract.normalize_node(record, original)
        if value["identity_key"] in nodes:
            raise ValueError("identity_import_duplicate_node")
        nodes[value["identity_key"]] = value
    for record in bundle["edges"]:
        value = contract.normalize_edge(record, original)
        if (
            value["edge_key"] in edges
            or value["parent_key"] not in nodes
            or value["member_key"] not in nodes
            or nodes[value["parent_key"]]["kind"] != "group"
        ):
            raise ValueError("identity_import_edge_reference_invalid")
        if value["semantics"] == "token_observed" and value["attributes"] != nodes[value["parent_key"]]["attributes"]:
            raise ValueError("identity_import_token_attributes_conflict")
        edges[value["edge_key"]] = value
    end = contract.normalize_end(bundle["end"], original)
    if (
        end["node_count"] != len(nodes)
        or end["edge_count"] != len(edges)
        or not set(original["root_keys"]) <= nodes.keys()
    ):
        raise ValueError("identity_import_counts_or_roots_invalid")
    current_run = contract.identifier(run_id)
    bundle["header"]["provenance"]["source_export_sha256"] = hashlib.sha256(raw).hexdigest()
    bundle["header"]["provenance"]["source_export_run_id"] = original["run_id"]
    for record in bundle_records(bundle):
        record["run_id"] = current_run
    # Revalidate the augmented provenance without refreshing source clocks.
    contract.normalize_header(bundle["header"])
    return bundle


def write_bundle(path, bundle, *, private_open=None):
    path = Path(path).absolute()
    if path.parent.resolve() != path.parent:
        raise ValueError("identity_export_parent_link_rejected")
    info = path.parent.stat()
    if os.name != "nt" and (info.st_uid not in {0, os.geteuid()} or info.st_mode & 0o022):
        raise ValueError("identity_export_parent_ownership_invalid")
    if os.name == "nt" and private_open is None:
        raise ValueError("identity_windows_export_private_acl_required")
    raw = contract.canonical(bundle)
    if len(raw) > MAX_IMPORT_BYTES:
        raise ValueError("identity_export_size_limit")
    temporary = path.with_name("." + path.name + "." + uuid.uuid4().hex + ".tmp")
    descriptor = (
        private_open(temporary)
        if private_open
        else os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path, follow_symlinks=False)  # Atomic, exclusive, never replace an export.
        if os.name != "nt":
            descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)
