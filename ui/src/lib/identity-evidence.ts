// Run-owned identity evidence DTOs; never an effective-authorization result.
// GET prefix /projects/{projectId}/runs/{runId}; both read:runs AND read:inventory + viewer.
// No effective authorization result is calculated. Names are secondary/untrusted labels.
export type IdentityKey = string; // exactly64 lowercase hex; project/run/snapshot IDs are UUID strings.
export type IdentityIssuer = {
  namespace: "entra_tenant" | "windows_domain_sid" | "windows_server_guid" | "windows_machine_guid";
  id: string;
  cloud: "global" | "gcc-high" | "dod" | "china" | null;
};
export type IdentityAttributes = { enabled?: boolean; deny_only?: boolean };
export type IdentityBoundedMetadata =
  | null
  | boolean
  | number
  | string
  | IdentityBoundedMetadata[]
  | { [key: string]: IdentityBoundedMetadata };
export interface IdentityBase {
  schema_version: 1;
  contract: "identity_membership_v1";
  project_id: string;
  run_id: string;
  run_status: "COMPLETE" | "FAILED";
  limits: {
    page_items: 200;
    paths: 10;
    depth: 8;
    visited_edges: 1000;
    analysis_states: 1000;
    acl_principals: 100;
    matching_entries: 200;
    response_bytes: 1048576;
  };
}
export interface IdentitySnapshot {
  id: string;
  snapshot_key: string;
  run_id: string;
  contract: string;
  supported: boolean;
  provider: "entra_id" | "windows_sid";
  issuer: IdentityIssuer | null;
  scope_kind: "selected_groups" | "windows_directory_import" | "windows_token" | "unsupported";
  root_keys: IdentityKey[];
  provenance: IdentityBoundedMetadata;
  provenance_basis: "project_uploader_assertion";
  state: "collecting" | "complete" | "partial" | "failed";
  stored_state: "collecting" | "complete" | "partial" | "failed";
  run_reconciliation_confirmed: boolean;
  declared_retrieval: string;
  consumed_retrieval: string;
  declared_semantic_completeness: string;
  semantic_completeness: string;
  node_count: number;
  edge_count: number;
  consumer_errors: number;
  digest: string | null;
  temporal_valid: boolean;
  started_at: string;
  as_of: string;
  expires_at: string;
  completed_at: string | null;
  freshness: "fresh" | "stale" | "clock_questionable" | "unknown";
  limitations: string[];
}
export interface IdentityNode {
  identity_key: IdentityKey;
  namespace: "entra_object_id" | "windows_sid";
  authority: string;
  native_id: string;
  kind: "user" | "group" | "device" | "application" | "unknown";
  display_name: string | null;
  issuer: IdentityIssuer;
  attributes: IdentityAttributes;
}
export interface IdentityEdge {
  edge_key: IdentityKey;
  parent_key: IdentityKey;
  member_key: IdentityKey;
  semantics: "direct_membership" | "token_observed";
  attributes: IdentityAttributes;
}
export interface IdentityEvidencePath {
  identity_keys: IdentityKey[];
  edge_keys: IdentityKey[];
  nodes: IdentityNode[];
  edges: IdentityEdge[];
  token_attributes_restrict_allow: boolean;
  historical_observation_only: true;
}
export interface IdentitySnapshotList extends IdentityBase {
  coverage_state: "complete" | "partial" | "unknown" | "not_assessed";
  items: IdentitySnapshot[];
  next_cursor: string | null;
  truncated: boolean;
  limitations: string[];
}
export interface IdentityNodePage extends IdentityBase {
  snapshot: IdentitySnapshot;
  items: IdentityNode[];
  next_cursor: string | null;
  truncated: boolean;
}
export interface IdentityEdgePage extends IdentityBase {
  snapshot: IdentitySnapshot;
  items: IdentityEdge[];
  next_cursor: string | null;
  truncated: boolean;
}
export interface IdentityMembershipPaths extends IdentityBase {
  snapshot: IdentitySnapshot;
  subject_key: IdentityKey;
  group_key: IdentityKey;
  state: "observed_path" | "not_observed" | "unknown";
  paths: IdentityEvidencePath[];
  visited_edges: number;
  analysis_states: number;
  truncated: boolean;
  limitations: string[];
  effective_decision: "unknown";
  historical_observation_only: true;
}
export interface IdentityBinding {
  principal_id: number;
  identity_key: IdentityKey;
  basis:
    | "exact_canonical_identity"
    | "exact_legacy_entra_run_tenant_cloud"
    | "explicit_directory_domain_sid"
    | "exact_directory_server_guid_and_sid";
  native_id: string;
  namespace: string;
  authority: string;
  display_name: string | null;
  direct_subject_identity: boolean;
  path_indices: number[];
}
export interface IdentityDirectEntry {
  id: number;
  assessment_id: number;
  principal_id: number;
  entry_key: string;
  entry_kind: string;
  entry_effect: string;
  inherited_state: string;
  evidence_hash: string | null;
  normalized_rights: string[];
  rights_truncated: boolean;
  expiration_at: string | null;
}
export interface IdentityResourceExplanation extends IdentityBase {
  snapshot: IdentitySnapshot;
  subject: IdentityNode;
  resource: { id: number; name: string; provider: string | null; endpoint_id: number };
  bindings: IdentityBinding[];
  paths: IdentityEvidencePath[];
  direct_entries: IdentityDirectEntry[];
  visited_edges: number;
  analysis_states: number;
  observed_acl_principals: number;
  assessments_truncated: boolean;
  principals_truncated: boolean;
  entries_truncated: boolean;
  truncated: boolean;
  limitations: string[];
  effective_decision: "unknown";
  historical_observation_only: true;
}

export const IDENTITY_KEY = /^[0-9a-f]{64}$/;
export const IDENTITY_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
type RecordValue = Record<string, unknown>;
export type IdentityReadScope = {
  projectId: string;
  runId: string;
  snapshotId?: string;
  digest?: string | null;
};
const INVALID =
  "Stored identity evidence returned an incomplete or unsupported response. Reload this evidence scope; no access decision has been inferred.";
function requireValue(condition: unknown): asserts condition {
  if (!condition) throw new Error(INVALID);
}
function record(value: unknown): RecordValue {
  requireValue(value && typeof value === "object" && !Array.isArray(value));
  return value as RecordValue;
}
function text(value: unknown, limit = 1024): value is string {
  return typeof value === "string" && value.length <= limit;
}
function oneOf(value: unknown, values: readonly string[]): boolean {
  return typeof value === "string" && values.includes(value);
}
function count(value: unknown, maximum = Number.MAX_SAFE_INTEGER): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 && value <= maximum;
}
function bool(value: unknown): value is boolean {
  return typeof value === "boolean";
}
function key(value: unknown): value is string {
  return typeof value === "string" && IDENTITY_KEY.test(value);
}
function id(value: unknown): value is string {
  return typeof value === "string" && IDENTITY_ID.test(value);
}
function list<T>(value: unknown, maximum: number, valid: (item: unknown) => item is T): T[] {
  requireValue(Array.isArray(value) && value.length <= maximum && value.every(valid));
  return value;
}
function strings(value: unknown, maximum = 100): string[] {
  return list(value, maximum, (item): item is string => text(item));
}
function cursor(value: unknown): void {
  requireValue(value === null || (text(value, 8192) && value.length > 0));
}
function metadata(value: unknown, depth = 0): boolean {
  if (depth > 3) return false;
  if (
    value === null ||
    bool(value) ||
    (typeof value === "number" && Number.isFinite(value)) ||
    text(value)
  )
    return true;
  if (Array.isArray(value))
    return value.length <= 32 && value.every((item) => metadata(item, depth + 1));
  return (
    !!value &&
    typeof value === "object" &&
    Object.keys(value).length <= 32 &&
    Object.entries(value).every(([name, item]) => text(name, 128) && metadata(item, depth + 1))
  );
}
function issuer(value: unknown): value is IdentityIssuer {
  const item = record(value);
  return (
    oneOf(item.namespace, [
      "entra_tenant",
      "windows_domain_sid",
      "windows_server_guid",
      "windows_machine_guid",
    ]) &&
    text(item.id, 256) &&
    (item.cloud === null || oneOf(item.cloud, ["global", "gcc-high", "dod", "china"]))
  );
}
function attributes(value: unknown): value is IdentityAttributes {
  const item = record(value);
  return (
    Object.keys(item).length <= 2 &&
    Object.entries(item).every(([name, flag]) => ["enabled", "deny_only"].includes(name) && bool(flag))
  );
}
function snapshot(value: unknown, scope: IdentityReadScope): IdentitySnapshot {
  const item = record(value);
  requireValue(
    id(item.id) && item.run_id === scope.runId && (!scope.snapshotId || item.id === scope.snapshotId),
  );
  requireValue(
    text(item.snapshot_key, 256) &&
      text(item.contract, 128) &&
      bool(item.supported) &&
      (!item.supported || item.contract === "identity_membership_v1"),
  );
  requireValue(
    oneOf(item.provider, ["entra_id", "windows_sid"]) &&
      oneOf(item.scope_kind, [
        "selected_groups",
        "windows_directory_import",
        "windows_token",
        "unsupported",
      ]),
  );
  requireValue(item.issuer === null || issuer(item.issuer));
  requireValue(!item.supported || item.issuer !== null);
  list(item.root_keys, 100, key);
  requireValue(metadata(item.provenance) && item.provenance_basis === "project_uploader_assertion");
  requireValue(
    oneOf(item.state, ["collecting", "complete", "partial", "failed"]) &&
      oneOf(item.stored_state, ["collecting", "complete", "partial", "failed"]),
  );
  requireValue(bool(item.run_reconciliation_confirmed) && bool(item.temporal_valid));
  for (const field of [
    "declared_retrieval",
    "consumed_retrieval",
    "declared_semantic_completeness",
    "semantic_completeness",
  ])
    requireValue(text(item[field], 128));
  for (const field of ["node_count", "edge_count", "consumer_errors"]) requireValue(count(item[field]));
  requireValue(item.digest === null || key(item.digest));
  if (scope.digest !== undefined) requireValue(item.digest === scope.digest);
  for (const field of ["started_at", "as_of", "expires_at"])
    requireValue(text(item[field], 80) && Number.isFinite(Date.parse(item[field] as string)));
  requireValue(
    item.completed_at === null ||
      (text(item.completed_at, 80) && Number.isFinite(Date.parse(item.completed_at))),
  );
  requireValue(oneOf(item.freshness, ["fresh", "stale", "clock_questionable", "unknown"]));
  strings(item.limitations);
  return item as unknown as IdentitySnapshot;
}
function node(value: unknown): value is IdentityNode {
  const item = record(value);
  return (
    key(item.identity_key) &&
    oneOf(item.namespace, ["entra_object_id", "windows_sid"]) &&
    text(item.authority, 512) &&
    text(item.native_id, 512) &&
    oneOf(item.kind, ["user", "group", "device", "application", "unknown"]) &&
    (item.display_name === null || text(item.display_name)) &&
    issuer(item.issuer) &&
    attributes(item.attributes)
  );
}
function edge(value: unknown): value is IdentityEdge {
  const item = record(value);
  return (
    key(item.edge_key) &&
    key(item.parent_key) &&
    key(item.member_key) &&
    oneOf(item.semantics, ["direct_membership", "token_observed"]) &&
    attributes(item.attributes)
  );
}
function nodeMatchesSnapshot(node: IdentityNode, snapshot: IdentitySnapshot): boolean {
  return (
    !!snapshot.issuer &&
    node.issuer.namespace === snapshot.issuer.namespace &&
    node.issuer.id === snapshot.issuer.id &&
    node.issuer.cloud === snapshot.issuer.cloud &&
    node.namespace === (snapshot.provider === "entra_id" ? "entra_object_id" : "windows_sid")
  );
}
function path(value: unknown): value is IdentityEvidencePath {
  const item = record(value),
    keys = list(item.identity_keys, 9, key),
    edgeKeys = list(item.edge_keys, 8, key),
    nodes = list(item.nodes, 9, node),
    edges = list(item.edges, 8, edge);
  return (
    keys.length >= 2 &&
    edgeKeys.length === keys.length - 1 &&
    nodes.length === keys.length &&
    edges.length === edgeKeys.length &&
    nodes.every((value, index) => value.identity_key === keys[index]) &&
    edges.every(
      (value, index) =>
        value.edge_key === edgeKeys[index] &&
        value.member_key === keys[index] &&
        value.parent_key === keys[index + 1],
    ) &&
    bool(item.token_attributes_restrict_allow) &&
    item.historical_observation_only === true
  );
}
function base(value: unknown, scope: IdentityReadScope): RecordValue {
  const item = record(value),
    limits = record(item.limits);
  requireValue(
    item.schema_version === 1 &&
      item.contract === "identity_membership_v1" &&
      item.project_id === scope.projectId &&
      item.run_id === scope.runId &&
      oneOf(item.run_status, ["COMPLETE", "FAILED"]),
  );
  for (const [name, maximum] of Object.entries({
    page_items: 200,
    paths: 10,
    depth: 8,
    visited_edges: 1000,
    analysis_states: 1000,
    acl_principals: 100,
    matching_entries: 200,
    response_bytes: 1048576,
  }))
    requireValue(limits[name] === maximum);
  return item;
}
export function identitySnapshots(value: unknown, scope: IdentityReadScope): IdentitySnapshotList {
  const item = base(value, scope);
  requireValue(oneOf(item.coverage_state, ["complete", "partial", "unknown", "not_assessed"]));
  requireValue(Array.isArray(item.items) && item.items.length <= 50);
  item.items.forEach((value) => snapshot(value, scope));
  requireValue(new Set(item.items.map((value) => record(value).id)).size === item.items.length);
  cursor(item.next_cursor);
  requireValue(bool(item.truncated));
  strings(item.limitations);
  return item as unknown as IdentitySnapshotList;
}
export function identityNodes(
  value: unknown,
  scope: IdentityReadScope,
  expectedKind?: string,
): IdentityNodePage {
  const item = base(value, scope);
  const selected = snapshot(item.snapshot, scope);
  const nodes = list(item.items, 200, node);
  requireValue(nodes.every((value) => nodeMatchesSnapshot(value, selected)));
  requireValue(new Set(nodes.map((value) => value.identity_key)).size === nodes.length);
  requireValue(
    expectedKind === undefined ||
      (oneOf(expectedKind, ["user", "group", "device", "application", "unknown"]) &&
        nodes.every((value) => value.kind === expectedKind)),
  );
  cursor(item.next_cursor);
  requireValue(bool(item.truncated));
  return item as unknown as IdentityNodePage;
}
export function identityEdges(
  value: unknown,
  scope: IdentityReadScope,
  filters: { parentKey?: string; memberKey?: string } = {},
): IdentityEdgePage {
  const item = base(value, scope);
  snapshot(item.snapshot, scope);
  const edges = list(item.items, 200, edge);
  requireValue(new Set(edges.map((value) => value.edge_key)).size === edges.length);
  requireValue(
    edges.every(
      (value) =>
        (!filters.parentKey || value.parent_key === filters.parentKey) &&
        (!filters.memberKey || value.member_key === filters.memberKey),
    ),
  );
  cursor(item.next_cursor);
  requireValue(bool(item.truncated));
  return item as unknown as IdentityEdgePage;
}
export function identityPaths(
  value: unknown,
  scope: IdentityReadScope,
  subjectKey: string,
  groupKey: string,
): IdentityMembershipPaths {
  const item = base(value, scope);
  const selected = snapshot(item.snapshot, scope);
  const paths = list(item.paths, 10, path);
  requireValue(paths.every((path) => path.nodes.every((value) => nodeMatchesSnapshot(value, selected))));
  requireValue(
    item.subject_key === subjectKey &&
      item.group_key === groupKey &&
      oneOf(item.state, ["observed_path", "not_observed", "unknown"]),
  );
  requireValue(
    paths.every(
      (path) => path.identity_keys[0] === subjectKey && path.identity_keys.at(-1) === groupKey,
    ),
  );
  requireValue(item.state !== "observed_path" || paths.length > 0);
  requireValue(
    count(item.visited_edges, 1000) &&
      count(item.analysis_states, 1000) &&
      bool(item.truncated) &&
      item.effective_decision === "unknown" &&
      item.historical_observation_only === true,
  );
  strings(item.limitations);
  return item as unknown as IdentityMembershipPaths;
}
export function identityExplanation(
  value: unknown,
  scope: IdentityReadScope,
  subjectKey: string,
  resourceId: number,
): IdentityResourceExplanation {
  const item = base(value, scope);
  const selected = snapshot(item.snapshot, scope);
  requireValue(node(item.subject) && item.subject.identity_key === subjectKey);
  requireValue(nodeMatchesSnapshot(item.subject, selected));
  const resource = record(item.resource);
  requireValue(
    resource.id === resourceId &&
      text(resource.name) &&
      (resource.provider === null || text(resource.provider, 128)) &&
      count(resource.endpoint_id),
  );
  const paths = list(item.paths, 10, path);
  requireValue(paths.every((path) => path.identity_keys[0] === subjectKey));
  requireValue(paths.every((path) => path.nodes.every((value) => nodeMatchesSnapshot(value, selected))));
  list(item.bindings, 100, (value): value is IdentityBinding => {
    const binding = record(value);
    requireValue(
      Array.isArray(binding.path_indices) &&
        binding.path_indices.length <= 10 &&
        binding.path_indices.every((index) => count(index, paths.length - 1)),
    );
    return (
      count(binding.principal_id) &&
      key(binding.identity_key) &&
      oneOf(binding.basis, [
        "exact_canonical_identity",
        "exact_legacy_entra_run_tenant_cloud",
        "explicit_directory_domain_sid",
        "exact_directory_server_guid_and_sid",
      ]) &&
      text(binding.native_id, 512) &&
      text(binding.namespace, 128) &&
      text(binding.authority, 512) &&
      (binding.display_name === null || text(binding.display_name)) &&
      bool(binding.direct_subject_identity)
    );
  });
  list(item.direct_entries, 200, (value): value is IdentityDirectEntry => {
    const entry = record(value);
    strings(entry.normalized_rights, 32);
    return (
      [entry.id, entry.assessment_id, entry.principal_id].every((value) => count(value)) &&
      text(entry.entry_key, 4096) &&
      text(entry.entry_kind, 128) &&
      text(entry.entry_effect, 128) &&
      text(entry.inherited_state, 128) &&
      (entry.evidence_hash === null || text(entry.evidence_hash, 128)) &&
      bool(entry.rights_truncated) &&
      (entry.expiration_at === null || text(entry.expiration_at, 80))
    );
  });
  requireValue(
    count(item.visited_edges, 1000) &&
      count(item.analysis_states, 1000) &&
      count(item.observed_acl_principals, 100),
  );
  for (const field of [
    "assessments_truncated",
    "principals_truncated",
    "entries_truncated",
    "truncated",
  ])
    requireValue(bool(item[field]));
  requireValue(item.effective_decision === "unknown" && item.historical_observation_only === true);
  strings(item.limitations);
  return item as unknown as IdentityResourceExplanation;
}

export function identityReadFailure(error: unknown): {
  title: string;
  message: string;
  reload: boolean;
  tone: "info" | "warning" | "error";
} {
  const value = error && typeof error === "object" ? (error as { detailCode?: unknown }) : {};
  const messages: Record<string, [string, string, boolean]> = {
    IDENTITY_INGEST_PENDING: [
      "Identity evidence is not published yet",
      "Wait for ingestion to finish, then reload. No early snapshot details are being shown.",
      true,
    ],
    IDENTITY_SNAPSHOT_NOT_FINALIZED: [
      "Snapshot finalization is unconfirmed",
      "The consumer digest is not finalized. Reload the snapshots before choosing a subject.",
      true,
    ],
    IDENTITY_CONTRACT_UNSUPPORTED: [
      "Snapshot contract is unsupported",
      "This version cannot interpret the stored identity details. Choose a supported snapshot; no membership or access decision is inferred.",
      true,
    ],
    IDENTITY_EVIDENCE_CHANGED: [
      "Stored evidence changed",
      "Discard the loaded pages and reload this evidence scope before continuing.",
      true,
    ],
    IDENTITY_CURSOR_INVALID: [
      "Identity page continuation expired or changed",
      "Loaded pages have been withdrawn. Reload the list; do not reuse the previous cursor.",
      true,
    ],
    IDENTITY_GROUP_REQUIRED: [
      "Select a stored group",
      "Membership paths require an exact stable group identity from this snapshot.",
      false,
    ],
    IDENTITY_EVIDENCE_INVALID: [
      "Stored identity evidence cannot be interpreted safely",
      "The API could not validate the stored evidence. No successful empty result or access decision is inferred.",
      true,
    ],
    IDENTITY_ANALYSIS_DEADLINE: [
      "Identity analysis reached its time limit",
      "The bounded analysis did not complete. Retry the explicit read or inspect a narrower stored scope.",
      false,
    ],
    IDENTITY_RESPONSE_LIMIT: [
      "Identity evidence exceeds the response limit",
      "No complete result is inferred. Reload and inspect a narrower stored scope.",
      true,
    ],
  };
  const match = typeof value.detailCode === "string" ? messages[value.detailCode] : null;
  const requestId =
    error instanceof Error ? error.message.match(/\(Request ID: [A-Za-z0-9._:-]{1,128}\)$/)?.[0] : null;
  return match
    ? {
        title: match[0],
        message: `${match[1]}${requestId ? ` ${requestId}` : ""}`,
        reload: match[2],
        tone:
          value.detailCode === "IDENTITY_INGEST_PENDING"
            ? "info"
            : value.detailCode === "IDENTITY_EVIDENCE_INVALID"
              ? "error"
              : "warning",
      }
    : {
        title: "Identity evidence unavailable",
        message:
          error instanceof Error
            ? error.message
            : "The evidence read failed. Retry when the API is available.",
        reload: false,
        tone: "error",
      };
}
