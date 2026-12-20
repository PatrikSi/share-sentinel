"""identity_membership_v1. Identical standard-library contract in all3 components.

These are producer-reported evidence identities, never login or authorization
claims. Display labels never participate in identity or membership matching.
"""

import hashlib
import json
import re
import uuid
from datetime import UTC, datetime, timedelta

CONTRACT = "identity_membership_v1"
RECORD_TYPES = frozenset({"identity_snapshot", "identity_node", "membership_edge", "identity_snapshot_end"})
MAX_SNAPSHOTS = 4
MAX_ROOTS = 100
MAX_NODES = 5000
MAX_EDGES = 10000
MAX_DEPTH = 8
MAX_RECORD_BYTES = 65536
MAX_METADATA_BYTES = 16384
MAX_FUTURE_SKEW = timedelta(minutes=5)
MAX_COLLECTION_INTERVAL = timedelta(hours=24)
MAX_EXPIRY_INTERVAL = timedelta(days=7)
CLOUDS = frozenset({"global", "gcc-high", "dod", "china"})
KINDS = frozenset({"user", "group", "device", "application", "unknown"})
SENSITIVE = re.compile(
    r"password|secret|access.?token|refresh.?token|authorization|cookie|private.?key|certificate", re.I
)
HEX_KEY = re.compile(r"[0-9a-f]{64}")
URL_SHAPED = re.compile(r"(?:[a-z][a-z0-9+.-]*:)?[/\\]{2}\S+", re.I)


def canonical(value):
    try:
        return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(
            "ascii"
        )
    except (TypeError, ValueError, RecursionError, OverflowError) as exc:
        raise ValueError("identity_json_invalid") from exc


def fingerprint(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def text(value, *, maximum=256, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value or len(value) > maximum or value != value.strip():
        raise ValueError("identity_text_invalid")
    if any(ord(char) < 32 or ord(char) == 127 or 0xD800 <= ord(char) <= 0xDFFF for char in value):
        raise ValueError("identity_text_invalid")
    return value


def identifier(value):
    value = text(value, maximum=36)
    if not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value):
        raise ValueError("identity_uuid_invalid")
    return str(uuid.UUID(value))


def timestamp(value):
    value = text(value, maximum=40)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise ValueError("identity_timestamp_invalid") from exc


def sid(value):
    value = text(value, maximum=184)
    if not re.fullmatch(r"S-1-[0-9]+(?:-[0-9]+){1,15}", value, re.I):
        raise ValueError("identity_sid_invalid")
    parts = value.split("-")
    numbers = [int(item) for item in parts[2:]]
    if numbers[0] > 281474976710655 or any(item > 4294967295 for item in numbers[1:]):
        raise ValueError("identity_sid_invalid")
    return "S-1-" + "-".join(str(item) for item in numbers)


def _keys(value, required, optional=()):
    if not isinstance(value, dict) or set(value) - set(required) - set(optional) or set(required) - set(value):
        raise ValueError("identity_record_fields_invalid")


def bounded_metadata(value, *, depth=0):
    """Explicitly bounded provenance, without credential-bearing extensions."""
    if depth > 3 or len(canonical(value)) > MAX_METADATA_BYTES:
        raise ValueError("identity_metadata_limit")
    if isinstance(value, dict):
        if len(value) > 32:
            raise ValueError("identity_metadata_limit")
        result = {}
        for key, item in value.items():
            key = text(key, maximum=80)
            if SENSITIVE.search(key):
                raise ValueError("identity_sensitive_metadata_rejected")
            result[key] = bounded_metadata(item, depth=depth + 1)
        return result
    if isinstance(value, list):
        if len(value) > 32:
            raise ValueError("identity_metadata_limit")
        return [bounded_metadata(item, depth=depth + 1) for item in value]
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int) and not isinstance(value, bool) and -2147483648 <= value <= 2147483647:
        return value
    if isinstance(value, str):
        value = text(value, maximum=1024)
        if URL_SHAPED.search(value):
            raise ValueError("identity_url_metadata_rejected")
        return value
    raise ValueError("identity_metadata_value_invalid")


def issuer(value, provider):
    _keys(value, {"namespace", "id"}, {"cloud"})
    namespace = text(value["namespace"], maximum=80)
    cloud = value.get("cloud")
    if provider == "entra_id":
        if namespace != "entra_tenant" or not isinstance(cloud, str) or cloud not in CLOUDS:
            raise ValueError("identity_issuer_invalid")
        native = identifier(value["id"])
    elif provider == "windows_sid":
        if cloud is not None or namespace not in {"windows_domain_sid", "windows_server_guid", "windows_machine_guid"}:
            raise ValueError("identity_issuer_invalid")
        native = sid(value["id"]) if namespace == "windows_domain_sid" else identifier(value["id"])
        if namespace == "windows_domain_sid" and not re.fullmatch(r"S-1-5-21-[0-9]+-[0-9]+-[0-9]+", native):
            raise ValueError("identity_domain_sid_invalid")
    else:
        raise ValueError("identity_provider_invalid")
    return {"namespace": namespace, "id": native, "cloud": cloud}


def stable_identity(value, header):
    _keys(value, {"native_id"}, {"namespace", "issuer", "authority", "identity_key"})
    provider = header["provider"]
    source_issuer = issuer(value.get("issuer", header["issuer"]), provider)
    if provider == "entra_id":
        if source_issuer != header["issuer"]:
            raise ValueError("identity_cross_tenant_node_rejected")
        native, namespace = identifier(value["native_id"]), "entra_object_id"
    else:
        native, namespace = sid(value["native_id"]), "windows_sid"
        # A local SAM SID and an AD domain SID share the same syntax. Preserve
        # explicit issuer scope; the prefix alone cannot establish domainhood.
        match = re.fullmatch(r"(S-1-5-21-[0-9]+-[0-9]+-[0-9]+)-[0-9]+", native)
        if header["scope_kind"] == "windows_token" and source_issuer != header["issuer"]:
            raise ValueError("identity_token_scope_issuer_mismatch")
        if source_issuer["namespace"] == "windows_domain_sid":
            if not match or source_issuer["id"] != match[1]:
                raise ValueError("identity_sid_issuer_mismatch")
    authority = source_issuer["namespace"] + ":v1:" + fingerprint(source_issuer)
    normalized = {"namespace": namespace, "authority": authority, "native_id": native, "issuer": source_issuer}
    normalized["identity_key"] = fingerprint({"provider": provider, **normalized})
    if value.get("namespace", namespace) != namespace or value.get("authority", authority) != authority:
        raise ValueError("identity_stable_binding_mismatch")
    # Producer keys are hints. Consumers always own the canonical key.
    return normalized


def _integer(value, *, maximum):
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= maximum:
        raise ValueError("identity_count_invalid")
    return value


def _attributes(value):
    _keys(value, set(), {"enabled", "deny_only"})
    if any(not isinstance(item, bool) for item in value.values()):
        raise ValueError("identity_attributes_invalid")
    if value.get("enabled") and value.get("deny_only"):
        raise ValueError("identity_attributes_contradictory")
    return dict(value)


def _base(raw, expected_type):
    if not isinstance(raw, dict) or not {"type", "contract", "run_id", "snapshot_id"} <= raw.keys():
        raise ValueError("identity_record_fields_invalid")
    if len(canonical(raw)) > MAX_RECORD_BYTES or raw.get("type") != expected_type or raw.get("contract") != CONTRACT:
        raise ValueError("identity_record_contract_or_limit")
    return {
        "type": expected_type,
        "contract": CONTRACT,
        "run_id": identifier(raw["run_id"]),
        "snapshot_id": identifier(raw["snapshot_id"]),
    }


def normalize_header(raw):
    required = {
        "type",
        "contract",
        "run_id",
        "snapshot_id",
        "provider",
        "issuer",
        "scope_kind",
        "roots",
        "started_at",
        "as_of",
        "expires_at",
        "provenance",
    }
    _keys(raw, required, {"limitations"})
    result = _base(raw, "identity_snapshot")
    provider = raw["provider"]
    if not isinstance(provider, str) or provider not in {"entra_id", "windows_sid"}:
        raise ValueError("identity_provider_invalid")
    scope = text(raw["scope_kind"], maximum=40)
    if scope not in ({"selected_groups"} if provider == "entra_id" else {"windows_token", "windows_directory_import"}):
        raise ValueError("identity_scope_invalid")
    result.update(provider=provider, issuer=issuer(raw["issuer"], provider), scope_kind=scope)
    if not isinstance(raw["roots"], list) or not 1 <= len(raw["roots"]) <= MAX_ROOTS:
        raise ValueError("identity_root_limit")
    roots = [stable_identity(item, result) for item in raw["roots"]]
    if len({item["identity_key"] for item in roots}) != len(roots):
        raise ValueError("identity_duplicate_roots")
    started, as_of, expires = [timestamp(raw[name]) for name in ["started_at", "as_of", "expires_at"]]
    if (
        not started <= as_of
        or as_of - started > MAX_COLLECTION_INTERVAL
        or not as_of < expires
        or expires - as_of > MAX_EXPIRY_INTERVAL
    ):
        raise ValueError("identity_time_interval_invalid")
    provenance = raw["provenance"]
    if (
        not isinstance(provenance, dict)
        or not {"method", "collector", "collector_version", "consistency"} <= provenance.keys()
    ):
        raise ValueError("identity_provenance_required")
    for field in ["method", "collector", "collector_version", "consistency"]:
        text(provenance[field], maximum=120)
    if provenance["consistency"] not in {"non_transactional_listing", "token_observation", "imported_snapshot"}:
        raise ValueError("identity_consistency_invalid")
    result.update(
        roots=roots,
        root_keys=sorted(item["identity_key"] for item in roots),
        started_at=started.isoformat(),
        as_of=as_of.isoformat(),
        expires_at=expires.isoformat(),
        provenance=bounded_metadata(provenance),
        limitations=limitations(raw.get("limitations", [])),
    )
    if len(canonical(result)) > 60000:
        raise ValueError("identity_normalized_header_limit")
    return result


def limitations(value):
    if not isinstance(value, list) or len(value) > 64:
        raise ValueError("identity_limitation_limit")
    return list(dict.fromkeys(text(item, maximum=160) for item in value))


def normalize_node(raw, header):
    _keys(raw, {"type", "contract", "run_id", "snapshot_id", "identity", "kind"}, {"display_name", "attributes"})
    result = _base(raw, "identity_node")
    if (
        result["run_id"] != header["run_id"]
        or result["snapshot_id"] != header["snapshot_id"]
        or not isinstance(raw["kind"], str)
        or raw["kind"] not in KINDS
    ):
        raise ValueError("identity_node_scope_or_kind_invalid")
    result.update(
        **stable_identity(raw["identity"], header),
        kind=raw["kind"],
        display_name=text(raw.get("display_name"), maximum=256, optional=True),
        attributes=_attributes(raw.get("attributes", {})),
    )
    if result["attributes"] and header["scope_kind"] != "windows_token":
        raise ValueError("identity_token_attributes_outside_token_scope")
    return result


def normalize_edge(raw, header):
    _keys(raw, {"type", "contract", "run_id", "snapshot_id", "parent_key", "member_key", "semantics"}, {"attributes"})
    result = _base(raw, "membership_edge")
    if result["run_id"] != header["run_id"] or result["snapshot_id"] != header["snapshot_id"]:
        raise ValueError("identity_edge_scope_invalid")
    parent, member = raw["parent_key"], raw["member_key"]
    if (
        not isinstance(parent, str)
        or not isinstance(member, str)
        or not HEX_KEY.fullmatch(parent)
        or not HEX_KEY.fullmatch(member)
    ):
        raise ValueError("identity_edge_key_invalid")
    semantics = "token_observed" if header["scope_kind"] == "windows_token" else "direct_membership"
    if raw["semantics"] != semantics:
        raise ValueError("identity_edge_semantics_invalid")
    attributes = _attributes(raw.get("attributes", {}))
    if semantics == "direct_membership" and attributes:
        raise ValueError("identity_direct_edge_attributes_invalid")
    if semantics == "token_observed" and set(attributes) != {"enabled", "deny_only"}:
        raise ValueError("identity_token_edge_attributes_required")
    result.update(parent_key=parent, member_key=member, semantics=semantics, attributes=attributes)
    result["edge_key"] = fingerprint({"parent_key": parent, "member_key": member, "semantics": semantics})
    return result


def normalize_end(raw, header):
    _keys(
        raw,
        {
            "type",
            "contract",
            "run_id",
            "snapshot_id",
            "completed_at",
            "node_count",
            "edge_count",
            "retrieval_state",
            "semantic_completeness",
        },
        {"limitations", "omitted_count"},
    )
    result = _base(raw, "identity_snapshot_end")
    completed = timestamp(raw["completed_at"])
    started, as_of = timestamp(header["started_at"]), timestamp(header["as_of"])
    if (
        result["run_id"] != header["run_id"]
        or result["snapshot_id"] != header["snapshot_id"]
        or not as_of <= completed
        or completed - started > MAX_COLLECTION_INTERVAL
    ):
        raise ValueError("identity_end_scope_or_time_invalid")
    if (
        not isinstance(raw["retrieval_state"], str)
        or not isinstance(raw["semantic_completeness"], str)
        or raw["retrieval_state"] not in {"complete", "partial", "failed", "not_assessed"}
        or raw["semantic_completeness"] not in {"partial", "reported_complete", "unknown"}
    ):
        raise ValueError("identity_completeness_invalid")
    result.update(
        completed_at=completed.isoformat(),
        node_count=_integer(raw["node_count"], maximum=MAX_NODES),
        edge_count=_integer(raw["edge_count"], maximum=MAX_EDGES),
        omitted_count=_integer(raw.get("omitted_count", 0), maximum=1000000),
        retrieval_state=raw["retrieval_state"],
        semantic_completeness=raw["semantic_completeness"],
        limitations=limitations(raw.get("limitations", [])),
    )
    return result
