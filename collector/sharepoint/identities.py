"""Opt-in selected-group Graph v1.0 membership evidence; GET only."""

import time
from collections import deque
from dataclasses import dataclass
from urllib.parse import urlparse

import identity_contract as contract
from identity_snapshot import SnapshotBuilder

from .graph import GraphAPIError, GraphProtocolError

GROUP_SCOPES = frozenset(
    {
        "GroupMember.ReadBasic.All",
        "GroupMember.Read.All",
        "GroupMember.ReadWrite.All",
        "Group.ReadBasic.All",
        "Group.Read.All",
        "Group.ReadWrite.All",
        "Directory.Read.All",
        "Directory.ReadWrite.All",
    }
)
KINDS = {
    "#microsoft.graph.user": "user",
    "#microsoft.graph.group": "group",
    "#microsoft.graph.device": "device",
    "#microsoft.graph.servicePrincipal": "application",
}


@dataclass(frozen=True)
class IdentityCollectionConfig:
    groups: tuple[str, ...]
    max_groups: int = 500
    max_nodes: int = contract.MAX_NODES
    max_edges: int = contract.MAX_EDGES
    max_depth: int = contract.MAX_DEPTH
    max_http_attempts: int = 500
    max_seconds: int = 600
    expiry_hours: int = 24
    hidden_membership: bool = False

    def __post_init__(self):
        if not 1 <= len(self.groups) <= contract.MAX_ROOTS or len(set(self.groups)) != len(self.groups):
            raise ValueError("identity_selected_group_limit_or_duplicate")
        for value in self.groups:
            if contract.identifier(value) != value:
                raise ValueError("identity_group_uuid_must_be_canonical")
        for value, maximum in [
            (self.max_groups, 500),
            (self.max_nodes, contract.MAX_NODES),
            (self.max_edges, contract.MAX_EDGES),
            (self.max_depth, contract.MAX_DEPTH),
            (self.max_http_attempts, 500),
            (self.max_seconds, 3600),
            (self.expiry_hours, 168),
        ]:
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError("identity_collection_limit_invalid")
        if (
            self.max_nodes < len(self.groups)
            or self.max_groups < len(self.groups)
            or not isinstance(self.hidden_membership, bool)
        ):
            raise ValueError("identity_root_budget_invalid")


class _DeadlineBudget:
    def __init__(self, budget, deadline):
        self.budget, self.deadline, self.expired = budget, deadline, False

    def reserve_attempt(self):
        if time.monotonic() >= self.deadline:
            self.expired = True
            return False
        return self.budget.reserve_attempt()

    def allow_retry_wait(self, seconds):
        if time.monotonic() + seconds >= self.deadline:
            self.expired = True
            return False
        return True


def collect_identity_snapshot(client, context, config, *, run_id, attempt_budget, collector_version):
    if context.cloud != client.cloud_profile.name:
        raise ValueError("identity_graph_cloud_mismatch")
    actual = client.token_context
    for field in ["tenant_id", "cloud", "auth_type", "client_id", "user_id"]:
        if getattr(actual, field) != getattr(context, field):
            raise ValueError("identity_graph_context_mismatch")
    native_actor = context.user_id if context.auth_type == "delegated" else context.client_id
    builder = SnapshotBuilder(
        run_id=run_id,
        provider="entra_id",
        issuer={"namespace": "entra_tenant", "id": context.tenant_id, "cloud": context.cloud},
        roots=[{"native_id": value} for value in config.groups],
        scope_kind="selected_groups",
        expiry_hours=config.expiry_hours,
        max_nodes=config.max_nodes,
        max_edges=config.max_edges,
        provenance={
            "method": "graph_groups_members_v1",
            "collector": "share-sentinel-sharepoint-collector",
            "collector_version": collector_version,
            "consistency": "non_transactional_listing",
            "auth_type": context.auth_type,
            "jwt_inspection": context.jwt_inspection,
            "source_identity_state": "unverified_native_ids" if native_actor else "unknown",
            "source_identity_fingerprint": contract.fingerprint(
                {
                    "cloud": context.cloud,
                    "tenant_id": context.tenant_id,
                    "auth_type": context.auth_type,
                    "client_id": context.client_id,
                    "user_id": context.user_id,
                }
            )
            if native_actor
            else None,
            "hidden_membership_requested": config.hidden_membership,
            "max_groups": config.max_groups,
            "max_depth": config.max_depth,
            "max_http_attempts": config.max_http_attempts,
        },
    )
    keys = {value: builder.add_node({"native_id": value}, "group") for value in config.groups}
    granted = set(context.scopes) | set(context.roles)
    reasons = {
        "graph_v1_service_principal_membership_omission",
        "caller_dependent_membership_visibility",
        "non_transactional_membership_listing",
    }
    opaque = context.jwt_inspection == "opaque_token_context_supplied_by_operator"
    if not opaque and not granted & GROUP_SCOPES:
        return builder.finish(
            retrieval_state="not_assessed", limitations=[*sorted(reasons), "membership_read_permission_not_present"]
        )
    if config.hidden_membership and "Member.Read.Hidden" not in granted:
        return builder.finish(
            retrieval_state="not_assessed", limitations=[*sorted(reasons), "hidden_membership_permission_not_confirmed"]
        )
    if not config.hidden_membership:
        reasons.add("hidden_membership_completeness_not_asserted")
    queue = deque((value, 0) for value in config.groups)
    queued, visited = set(config.groups), set()
    completed, partial, omitted, successful_pages = 0, 0, 0, 0
    unexpanded = set()
    budget = _DeadlineBudget(attempt_budget, time.monotonic() + config.max_seconds)
    stop = False
    while queue and not stop:
        group_id, depth = queue.popleft()
        if group_id in visited:
            continue
        if depth >= config.max_depth:
            reasons.add("membership_depth_limit")
            unexpanded.add(group_id)
            continue
        if time.monotonic() >= budget.deadline:
            reasons.add("membership_deadline_limit")
            stop = True
            break
        visited.add(group_id)
        parent_key, page_count = keys[group_id], 0
        try:
            for page in client.iter_pages(f"groups/{group_id}/members?$select=id&$top=100", attempt_budget=budget):
                page_count += 1
                values = page.get("value")
                if not isinstance(values, list) or len(values) > 999:
                    raise GraphProtocolError(status_code=None, code="identity_members_page_invalid")
                successful_pages += 1
                for raw in values:
                    if not isinstance(raw, dict):
                        raise GraphProtocolError(status_code=None, code="identity_member_invalid")
                    native = contract.identifier(raw.get("id"))
                    kind = (
                        KINDS.get(raw.get("@odata.type"), "unknown")
                        if isinstance(raw.get("@odata.type"), str)
                        else "unknown"
                    )
                    if kind == "unknown":
                        reasons.add("membership_object_type_unknown")
                    member_key = builder.add_node({"native_id": native}, kind)
                    keys[native] = member_key
                    builder.add_edge(parent_key, member_key)
                    if kind == "group" and native not in queued:
                        if len(queued) >= config.max_groups:
                            reasons.add("membership_group_limit")
                            unexpanded.add(native)
                        else:
                            queue.append((native, depth + 1))
                            queued.add(native)
                next_link = page.get("@odata.nextLink")
                if next_link is not None:
                    # Credential-origin checks remain in GraphClient; bind
                    # continuation to THIS selected group's membership path.
                    if not isinstance(next_link, str):
                        raise GraphProtocolError(status_code=None, code="identity_next_link_invalid")
                    validated = client._validated_url(next_link)
                    expected = urlparse(client.base_url).path.rstrip("/") + f"/groups/{group_id}/members"
                    if urlparse(validated).path.casefold() != expected.casefold():
                        raise GraphProtocolError(status_code=None, code="identity_next_link_scope_changed")
                    if page_count >= 100:
                        raise GraphProtocolError(status_code=None, code="identity_group_page_limit")
            completed += 1
        except GraphAPIError as exc:
            partial += 1
            reasons.add("membership_retrieval_partial" if page_count else "membership_group_retrieval_failed")
            if exc.status_code == 403:
                reasons.add("membership_permission_or_hidden_access_denied")
            elif exc.status_code == 401:
                reasons.add("membership_authentication_failed")
                stop = True
            elif exc.status_code == 429:
                reasons.add("membership_throttling_exhausted")
            if "budget" in exc.code:
                reasons.add("membership_http_attempt_budget_exhausted")
                stop = True
            if budget.expired:
                reasons.add("membership_deadline_limit")
                stop = True
            if exc.code in {"identity_next_link_scope_changed", "identity_group_page_limit", "pagination_cycle"}:
                reasons.add(exc.code)
        except ValueError as exc:
            partial += 1
            omitted += 1
            code = str(exc)
            reasons.add(
                code
                if code
                in {
                    "identity_node_limit",
                    "identity_edge_limit",
                    "identity_conflicting_node",
                    "identity_conflicting_edge",
                }
                else "membership_identity_record_invalid"
            )
            stop = True
    builder.header["provenance"].update(
        groups_attempted=len(visited),
        groups_completed=completed,
        groups_partial=partial,
        groups_not_expanded=len((queued - visited) | unexpanded),
        http_deadline_seconds=config.max_seconds,
    )
    retrieval = (
        "partial"
        if partial
        or stop
        or queue
        or any(value in reasons for value in ["membership_depth_limit", "membership_group_limit"])
        else "complete"
    )
    if not successful_pages and partial:
        retrieval = "failed"
    elif not successful_pages and stop:
        retrieval = "not_assessed"
    return builder.finish(retrieval_state=retrieval, limitations=sorted(reasons), omitted_count=omitted)
