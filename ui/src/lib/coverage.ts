import type { ComparisonCompatibility, ProjectComparison } from "@/lib/comparisons";

export type CoverageCounts = Record<"endpoints" | "resources" | "items" | "errors" | "actionable_issues" | "connection_observations", number | null>;
export type RunCoverageSnapshot = {
  id: string;
  name: string;
  created_at: string;
  status: string;
  counts: CoverageCounts;
  counts_provisional: boolean;
  coverage: {
    state: string;
    structural_complete: boolean | null;
    content_complete: boolean | null;
    files_included: boolean | null;
    permissions_assessed: boolean | null;
    permissions_complete: boolean | null;
    partial: boolean | null;
    reasons: string[];
  };
  context: Record<string, unknown>;
  monitoring: Record<string, unknown>;
  expected_declared_targets: number | null;
  limitations: string[];
};
export type SourceHistory = {
  source_id: string;
  generated_at: string;
  history_scope: "retained_source_runs";
  limitations: string[];
  items: Array<{ run: RunCoverageSnapshot; comparison: ProjectComparison | null }>;
  next_cursor: string | null;
};
export type ComparisonCoverage = {
  comparison_id: string;
  source_id: string | null;
  generated_at: string;
  baseline: RunCoverageSnapshot | null;
  current: RunCoverageSnapshot | null;
  compatibility: ComparisonCompatibility | null;
  algorithm: { version: string | null; current: boolean };
  comparison_state: string;
  conclusions_available: boolean;
  observed_count_deltas: Record<"endpoints" | "resources" | "items", number | null>;
  delta_semantics: "observed_inventory_counts_only";
  limitations: string[];
};

export function coverageCount(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? value.toLocaleString() : "Not recorded";
}

export function coverageDimension(value: boolean | null | undefined): string {
  return value === true ? "Complete" : value === false ? "Incomplete" : "Unknown";
}

export function sourceHistoryPath(projectId: string, sourceId: string): string {
  return `/projects/${encodeURIComponent(projectId)}/sources/${encodeURIComponent(sourceId)}/history`;
}
