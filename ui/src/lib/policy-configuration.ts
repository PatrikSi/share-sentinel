export const POLICY_IDS = [
  "sharepoint.anonymous_access",
  "sharepoint.broad_internal_access",
  "smb.write_observed",
  "resource.appeared",
  "resource.disappeared",
  "permission.evidence_changed",
  "comparison.indeterminate",
] as const;
export const POLICY_SEVERITIES = ["critical", "high", "medium", "low", "info"] as const;
export type PolicySeverity = (typeof POLICY_SEVERITIES)[number];
export type PolicySetting = {
  id: string;
  version: number;
  title: string;
  description: string;
  category: string;
  mode: "state" | "event";
  enabled: boolean;
  severity: PolicySeverity;
  evidence_requirements: string[];
  thresholds: Record<string, number>;
  threshold_schema: Record<
    string,
    { type: "integer"; minimum: number; maximum: number; default: number }
  >;
};
export type PolicyConfiguration = {
  schema_version: 1;
  revision: number;
  catalogue_version: 1;
  catalogue_hash: string;
  configuration_hash: string;
  policies: PolicySetting[];
  updated_at: string | null;
};
export type PolicyOverride = {
  id: string;
  enabled?: boolean;
  severity?: PolicySeverity;
  thresholds?: Record<string, number>;
};
export type PolicyHistoryEntry = PolicyConfiguration & {
  note: string;
  actor_user_id: string | null;
  rollback_revision: number | null;
};
export type PolicyHistory = { items: PolicyHistoryEntry[]; next_cursor: string | null };
export type PreviewSubject = { kind: "run" | "comparison"; id: string };
export type PolicySubjectOption = { id: string; label: string };
export type PolicyPreview = {
  configuration_hash: string;
  base_revision: number;
  subject: PreviewSubject;
  policies: Array<{
    id: string;
    matched: number;
    suppressed: number;
    unknown: number;
    samples: Array<{ evidence_id: number; result: "matched" | "suppressed" }>;
  }>;
  coverage: {
    scope: "retained_snapshot_only";
    examined: number;
    truncated: boolean;
    omitted_at_least: number;
    oversized_rows: number;
    complete: false;
    limitations: string[];
  };
};
export type PolicyProvenance = {
  snapshot_id: string;
  revision: number;
  configuration_hash: string;
  catalogue_version: number;
  catalogue_hash: string;
  legacy_default: boolean;
  effective_policy: {
    id: string;
    version: number;
    enabled: boolean;
    severity: PolicySeverity;
    thresholds: Record<string, number>;
  };
};
export const POLICY_PREVIEW_LIMITATIONS =
  "Preview examines retained evidence only. Missing, pruned, uncollected or incompatible evidence remains unknown. Zero matches do not prove absence; counts are not project-wide totals.";
const HASH = /^[a-f0-9]{64}$/;
export const POLICY_SUBJECT_ID = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i;
function invalid(): never {
  throw new Error(
    "Policy settings returned an invalid or unsupported response. Reload before publishing changes.",
  );
}
function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) invalid();
  return value as Record<string, unknown>;
}
function text(value: unknown, maximum: number, empty = false): value is string {
  return typeof value === "string" && (empty || value.length > 0) && value.length <= maximum;
}
function integer(value: unknown, maximum = 2147483647): value is number {
  return Number.isSafeInteger(value) && (value as number) >= 0 && (value as number) <= maximum;
}
function hash(value: unknown): value is string {
  return typeof value === "string" && HASH.test(value);
}
function severity(value: unknown): value is PolicySeverity {
  return POLICY_SEVERITIES.includes(value as PolicySeverity);
}
function thresholds(value: unknown, id: string): Record<string, number> {
  const row = object(value),
    keys = Object.keys(row);
  if (id === "smb.write_observed") {
    if (
      keys.length !== 1 ||
      !integer(row.minimum_allowed_capabilities, 6) ||
      row.minimum_allowed_capabilities < 1
    )
      invalid();
    return { minimum_allowed_capabilities: row.minimum_allowed_capabilities };
  }
  if (keys.length) invalid();
  return {};
}
function setting(value: unknown): PolicySetting {
  const row = object(value);
  if (
    !POLICY_IDS.includes(row.id as (typeof POLICY_IDS)[number]) ||
    row.version !== 1 ||
    !text(row.title, 240) ||
    !text(row.description, 4000, true) ||
    !text(row.category, 120) ||
    !["state", "event"].includes(String(row.mode)) ||
    typeof row.enabled !== "boolean" ||
    !severity(row.severity) ||
    !Array.isArray(row.evidence_requirements) ||
    row.evidence_requirements.length > 20 ||
    row.evidence_requirements.some((entry) => !text(entry, 1000))
  )
    invalid();
  const schema = object(row.threshold_schema);
  if (row.id === "smb.write_observed") {
    const threshold = object(schema.minimum_allowed_capabilities);
    if (
      Object.keys(schema).length !== 1 ||
      threshold.type !== "integer" ||
      threshold.minimum !== 1 ||
      threshold.maximum !== 6 ||
      threshold.default !== 1
    )
      invalid();
  } else if (Object.keys(schema).length) invalid();
  return {
    id: row.id as string,
    version: 1,
    title: row.title as string,
    description: row.description as string,
    category: row.category as string,
    mode: row.mode as PolicySetting["mode"],
    enabled: row.enabled as boolean,
    severity: row.severity as PolicySeverity,
    evidence_requirements: [...row.evidence_requirements] as string[],
    thresholds: thresholds(row.thresholds, row.id as string),
    threshold_schema:
      row.id === "smb.write_observed"
        ? { minimum_allowed_capabilities: { type: "integer", minimum: 1, maximum: 6, default: 1 } }
        : {},
  };
}
export function policyConfigurationResponse(value: unknown): PolicyConfiguration {
  const row = object(value);
  if (
    row.schema_version !== 1 ||
    row.catalogue_version !== 1 ||
    !integer(row.revision) ||
    !hash(row.catalogue_hash) ||
    !hash(row.configuration_hash) ||
    (row.updated_at !== null &&
      (!text(row.updated_at, 100) || !Number.isFinite(Date.parse(row.updated_at)))) ||
    !Array.isArray(row.policies) ||
    row.policies.length !== POLICY_IDS.length
  )
    invalid();
  const policies = row.policies.map(setting);
  if (new Set(policies.map((policy) => policy.id)).size !== POLICY_IDS.length) invalid();
  return {
    schema_version: 1,
    revision: row.revision as number,
    catalogue_version: 1,
    catalogue_hash: row.catalogue_hash as string,
    configuration_hash: row.configuration_hash as string,
    policies,
    updated_at: row.updated_at as string | null,
  };
}
export function policyHistoryResponse(value: unknown): PolicyHistory {
  const row = object(value);
  if (
    !Array.isArray(row.items) ||
    row.items.length > 50 ||
    (row.next_cursor !== null &&
      (typeof row.next_cursor !== "string" || !/^[1-9][0-9]{0,9}$/.test(row.next_cursor)))
  )
    invalid();
  const items = row.items.map((value) => {
    const entry = object(value),
      config = policyConfigurationResponse(entry);
    if (
      !text(entry.note, 1000, true) ||
      (entry.actor_user_id !== null && !text(entry.actor_user_id, 100)) ||
      (entry.rollback_revision !== null && !integer(entry.rollback_revision))
    )
      invalid();
    return {
      ...config,
      note: entry.note as string,
      actor_user_id: entry.actor_user_id as string | null,
      rollback_revision: entry.rollback_revision as number | null,
    };
  });
  if (
    items.some(
      (entry, index) => entry.revision < 1 || (index > 0 && items[index - 1].revision <= entry.revision),
    )
  )
    invalid();
  return { items, next_cursor: row.next_cursor as string | null };
}
export function policyOverrides(original: PolicySetting[], draft: PolicySetting[]): PolicyOverride[] {
  return draft.flatMap((policy) => {
    const previous = original.find((entry) => entry.id === policy.id);
    if (!previous) return [];
    const result: PolicyOverride = { id: policy.id };
    if (previous.enabled !== policy.enabled) result.enabled = policy.enabled;
    if (previous.severity !== policy.severity) result.severity = policy.severity;
    if (JSON.stringify(previous.thresholds) !== JSON.stringify(policy.thresholds))
      result.thresholds = { ...policy.thresholds };
    return Object.keys(result).length > 1 ? [result] : [];
  });
}
export function policyPreviewResponse(value: unknown): PolicyPreview {
  const row = object(value),
    subject = object(row.subject),
    coverage = object(row.coverage);
  if (
    row.schema_version !== 1 ||
    !hash(row.configuration_hash) ||
    !integer(row.base_revision) ||
    !["run", "comparison"].includes(String(subject.kind)) ||
    typeof subject.id !== "string" ||
    !POLICY_SUBJECT_ID.test(subject.id) ||
    !Array.isArray(row.policies) ||
    row.policies.length !== POLICY_IDS.length ||
    coverage.scope !== "retained_snapshot_only" ||
    coverage.complete !== false ||
    !integer(coverage.examined, 200) ||
    typeof coverage.truncated !== "boolean" ||
    !integer(coverage.omitted_at_least) ||
    !integer(coverage.oversized_rows, coverage.examined as number) ||
    !Array.isArray(coverage.limitations) ||
    coverage.limitations.length > 20 ||
    coverage.limitations.some((entry) => !text(entry, 2000))
  )
    invalid();
  const policies = row.policies.map((value) => {
    const entry = object(value);
    if (
      !POLICY_IDS.includes(entry.id as (typeof POLICY_IDS)[number]) ||
      ![entry.matched, entry.suppressed, entry.unknown].every((n) =>
        integer(n, coverage.examined as number),
      ) ||
      (entry.matched as number) + (entry.suppressed as number) + (entry.unknown as number) >
        (coverage.examined as number) ||
      !Array.isArray(entry.samples) ||
      entry.samples.length > 5
    )
      invalid();
    const samples = entry.samples.map((value) => {
      const sample = object(value);
      if (
        !integer(sample.evidence_id, Number.MAX_SAFE_INTEGER) ||
        !["matched", "suppressed"].includes(String(sample.result))
      )
        invalid();
      return {
        evidence_id: sample.evidence_id as number,
        result: sample.result as "matched" | "suppressed",
      };
    });
    return {
      id: entry.id as string,
      matched: entry.matched as number,
      suppressed: entry.suppressed as number,
      unknown: entry.unknown as number,
      samples,
    };
  });
  if (new Set(policies.map((entry) => entry.id)).size !== POLICY_IDS.length) invalid();
  return {
    configuration_hash: row.configuration_hash as string,
    base_revision: row.base_revision as number,
    subject: { kind: subject.kind as PreviewSubject["kind"], id: subject.id as string },
    policies,
    coverage: {
      scope: "retained_snapshot_only",
      examined: coverage.examined as number,
      truncated: coverage.truncated as boolean,
      omitted_at_least: coverage.omitted_at_least as number,
      oversized_rows: coverage.oversized_rows as number,
      complete: false,
      limitations: [...coverage.limitations] as string[],
    },
  };
}
export function policyProvenance(value: unknown): PolicyProvenance | null {
  try {
    const row = object(value),
      policy = object(row.effective_policy);
    if (
      typeof row.snapshot_id !== "string" ||
      !POLICY_SUBJECT_ID.test(row.snapshot_id) ||
      !integer(row.revision) ||
      !hash(row.configuration_hash) ||
      row.catalogue_version !== 1 ||
      !hash(row.catalogue_hash) ||
      typeof row.legacy_default !== "boolean" ||
      !POLICY_IDS.includes(policy.id as (typeof POLICY_IDS)[number]) ||
      policy.version !== 1 ||
      typeof policy.enabled !== "boolean" ||
      !severity(policy.severity)
    )
      return null;
    return {
      snapshot_id: row.snapshot_id,
      revision: row.revision,
      configuration_hash: row.configuration_hash,
      catalogue_version: 1,
      catalogue_hash: row.catalogue_hash,
      legacy_default: row.legacy_default,
      effective_policy: {
        id: policy.id as string,
        version: 1,
        enabled: policy.enabled,
        severity: policy.severity,
        thresholds: thresholds(policy.thresholds, policy.id as string),
      },
    };
  } catch {
    return null;
  }
}
