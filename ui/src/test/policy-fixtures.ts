import {
  POLICY_IDS,
  type PolicyConfiguration,
  type PolicyPreview,
  type PolicyProvenance,
  type PolicySetting,
} from "@/lib/policy-configuration";
export const policyTime = "2026-12-20T12:00:00Z";
export const policySubjectId = "00000000-0000-4000-8000-000000000001";
const titles = [
  "Anonymous SharePoint access",
  "Organization-wide SharePoint access",
  "SMB write capability observed",
  "Resource appeared",
  "Resource disappeared",
  "Permission evidence changed",
  "Comparison indeterminate",
];
export function configurationFixture(revision = 2): PolicyConfiguration {
  return {
    schema_version: 1,
    revision,
    catalogue_version: 1,
    catalogue_hash: "a".repeat(64),
    configuration_hash: "b".repeat(64),
    updated_at: revision ? policyTime : null,
    policies: POLICY_IDS.map((id, index): PolicySetting => ({
      id,
      version: 1,
      title: titles[index],
      description: "Bounded retained evidence from a built-in rule.",
      category: index < 3 ? "access" : "change",
      mode: index < 3 ? "state" : "event",
      enabled: true,
      severity: "high",
      evidence_requirements: ["Observed retained evidence"],
      thresholds: id === "smb.write_observed" ? { minimum_allowed_capabilities: 1 } : {},
      threshold_schema:
        id === "smb.write_observed"
          ? { minimum_allowed_capabilities: { type: "integer", minimum: 1, maximum: 6, default: 1 } }
          : {},
    })),
  };
}
export function historyFixture() {
  return {
    items: [2, 1].map((revision) => ({
      ...configurationFixture(revision),
      note: revision === 1 ? "Earlier reviewed configuration" : "Current configuration",
      actor_user_id: policySubjectId,
      rollback_revision: null,
    })),
    next_cursor: null as string | null,
  };
}
export function previewFixture(baseRevision = 2): PolicyPreview & { schema_version: 1 } {
  return {
    schema_version: 1,
    configuration_hash: "c".repeat(64),
    base_revision: baseRevision,
    subject: { kind: "run", id: policySubjectId },
    policies: POLICY_IDS.map((id) => ({
      id,
      matched: id === "smb.write_observed" ? 1 : 0,
      suppressed: 0,
      unknown: 0,
      samples: id === "smb.write_observed" ? [{ evidence_id: 7, result: "matched" }] : [],
    })),
    coverage: {
      scope: "retained_snapshot_only",
      examined: 5,
      truncated: false,
      omitted_at_least: 0,
      oversized_rows: 0,
      complete: false,
      limitations: ["Missing or uncollected evidence remains unknown."],
    },
  };
}
export function provenanceFixture(): PolicyProvenance {
  return {
    snapshot_id: policySubjectId,
    revision: 7,
    configuration_hash: "b".repeat(64),
    catalogue_version: 1,
    catalogue_hash: "a".repeat(64),
    legacy_default: false,
    effective_policy: {
      id: "smb.write_observed",
      version: 1,
      enabled: true,
      severity: "high",
      thresholds: { minimum_allowed_capabilities: 2 },
    },
  };
}
