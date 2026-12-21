import type { IdentityBase, IdentityNode, IdentitySnapshot } from "@/lib/identity-evidence";

export const IDENTITY_PROJECT = "11111111-1111-4111-8111-111111111111";
export const IDENTITY_RUN = "22222222-2222-4222-8222-222222222222";
export const IDENTITY_SNAPSHOT = "33333333-3333-4333-8333-333333333333";
export const IDENTITY_SUBJECT = "a".repeat(64);
export const IDENTITY_GROUP = "b".repeat(64);
export const IDENTITY_DIGEST = "d".repeat(64);
export const identityScope = {
  projectId: IDENTITY_PROJECT,
  runId: IDENTITY_RUN,
  snapshotId: IDENTITY_SNAPSHOT,
  digest: IDENTITY_DIGEST,
};
export const identityBase: IdentityBase = {
  schema_version: 1,
  contract: "identity_membership_v1",
  project_id: IDENTITY_PROJECT,
  run_id: IDENTITY_RUN,
  run_status: "COMPLETE",
  limits: {
    page_items: 200,
    paths: 10,
    depth: 8,
    visited_edges: 1000,
    analysis_states: 1000,
    acl_principals: 100,
    matching_entries: 200,
    response_bytes: 1048576,
  },
};
const issuer = {
  namespace: "entra_tenant" as const,
  id: "55555555-5555-4555-8555-555555555555",
  cloud: "global" as const,
};
export const identitySnapshot: IdentitySnapshot = {
  id: IDENTITY_SNAPSHOT,
  snapshot_key: "synthetic-source-snapshot",
  run_id: IDENTITY_RUN,
  contract: "identity_membership_v1",
  supported: true,
  provider: "entra_id",
  issuer,
  scope_kind: "selected_groups",
  root_keys: [IDENTITY_GROUP],
  provenance: { method: "graph_direct_members_v1", collector: "synthetic" },
  provenance_basis: "project_uploader_assertion",
  state: "partial",
  stored_state: "partial",
  run_reconciliation_confirmed: true,
  declared_retrieval: "complete",
  consumed_retrieval: "complete",
  declared_semantic_completeness: "partial",
  semantic_completeness: "partial",
  node_count: 2,
  edge_count: 1,
  consumer_errors: 0,
  digest: IDENTITY_DIGEST,
  temporal_valid: true,
  started_at: "2026-12-20T12:00:00Z",
  as_of: "2026-12-20T12:00:01Z",
  expires_at: "2026-12-21T12:00:01Z",
  completed_at: "2026-12-20T12:00:02Z",
  freshness: "fresh",
  limitations: ["graph_visibility_partial"],
};
export const identitySubject: IdentityNode = {
  identity_key: IDENTITY_SUBJECT,
  namespace: "entra_object_id",
  authority: "entra:global:55555555-5555-4555-8555-555555555555",
  native_id: "66666666-6666-4666-8666-666666666666",
  kind: "user",
  display_name: "Synthetic subject",
  issuer,
  attributes: {},
};
export const identityGroup: IdentityNode = {
  ...identitySubject,
  identity_key: IDENTITY_GROUP,
  native_id: "77777777-7777-4777-8777-777777777777",
  kind: "group",
  display_name: "Synthetic selected group",
};
export const identityEdge = {
  edge_key: "e".repeat(64),
  parent_key: IDENTITY_GROUP,
  member_key: IDENTITY_SUBJECT,
  semantics: "direct_membership" as const,
  attributes: {},
};
export const identityPath = {
  identity_keys: [IDENTITY_SUBJECT, IDENTITY_GROUP],
  edge_keys: [identityEdge.edge_key],
  nodes: [identitySubject, identityGroup],
  edges: [identityEdge],
  token_attributes_restrict_allow: false,
  historical_observation_only: true as const,
};
export function snapshotListFixture() {
  return {
    ...identityBase,
    coverage_state: "partial",
    items: [structuredClone(identitySnapshot)],
    next_cursor: null,
    truncated: false,
    limitations: ["graph_visibility_partial"],
  };
}
export function nodePageFixture(kind = "all") {
  return {
    ...identityBase,
    snapshot: structuredClone(identitySnapshot),
    items: structuredClone(kind === "group" ? [identityGroup] : [identitySubject, identityGroup]),
    next_cursor: null,
    truncated: false,
  };
}
export function edgePageFixture() {
  return {
    ...identityBase,
    snapshot: structuredClone(identitySnapshot),
    items: [structuredClone(identityEdge)],
    next_cursor: null,
    truncated: false,
  };
}
export function membershipPathsFixture() {
  return {
    ...identityBase,
    snapshot: structuredClone(identitySnapshot),
    subject_key: IDENTITY_SUBJECT,
    group_key: IDENTITY_GROUP,
    state: "observed_path",
    paths: [structuredClone(identityPath)],
    visited_edges: 1,
    analysis_states: 1,
    truncated: false,
    limitations: ["membership_observation_is_not_current_authorization"],
    effective_decision: "unknown",
    historical_observation_only: true,
  };
}
export function identityExplanationFixture() {
  return {
    ...identityBase,
    snapshot: structuredClone(identitySnapshot),
    subject: structuredClone(identitySubject),
    resource: { id: 7, name: "Synthetic documents", provider: "sharepoint", endpoint_id: 4 },
    bindings: [
      {
        principal_id: 9,
        identity_key: IDENTITY_GROUP,
        basis: "exact_canonical_identity",
        native_id: identityGroup.native_id,
        namespace: identityGroup.namespace,
        authority: identityGroup.authority,
        display_name: identityGroup.display_name,
        direct_subject_identity: false,
        path_indices: [0],
      },
    ],
    paths: [structuredClone(identityPath)],
    direct_entries: [
      {
        id: 10,
        assessment_id: 11,
        principal_id: 9,
        entry_key: "f".repeat(64),
        entry_kind: "sharing_permission",
        entry_effect: "allow",
        inherited_state: "unknown",
        evidence_hash: "0".repeat(64),
        normalized_rights: ["read"],
        rights_truncated: false,
        expiration_at: null,
      },
    ],
    visited_edges: 1,
    analysis_states: 1,
    observed_acl_principals: 1,
    assessments_truncated: false,
    principals_truncated: false,
    entries_truncated: false,
    truncated: false,
    limitations: ["direct_permission_entries_do_not_compute_effective_access"],
    effective_decision: "unknown",
    historical_observation_only: true,
  };
}
