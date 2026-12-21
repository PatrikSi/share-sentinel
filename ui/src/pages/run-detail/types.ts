import type { AccessCapabilities } from "@/components/access-capability-cell";
import type { AccessEvidenceSummary } from "@/lib/access-evidence";
import type { DiagnosticCategory, RunSummary } from "@/lib/run-diagnostics";
import type { CollectionContext, ProviderMetadata } from "@/lib/provider-context";

export type RunProgress = {
  line_offset?: number;
  last_error?: string;
  attempt_count?: number;
  next_retry_at?: string;
  [key: string]: unknown;
};

export type RunInfo = {
  id: string;
  name: string;
  description: string | null;
  status: string;
  created_at: string;
  artifact_size: number | null;
  artifact_sha256: string | null;
  artifact_content_type: string | null;
  target_scope: Record<string, unknown>;
  collection_context?: CollectionContext | null;
  ingest_progress: RunProgress;
  summary: RunSummary;
};
export type RunCompareOption = {
  id: string;
  name: string;
  status: string;
  created_at: string;
  collection_context?: CollectionContext | null;
};
export type ProjectRoleStatus = "idle" | "loading" | "ready" | "error";

export type Endpoint = {
  id: number;
  endpoint_key: string;
  ip: string | null;
  hostname: string | null;
  smb_signing: string | null;
  provider?: string | null;
  metadata?: ProviderMetadata | null;
};
export type Resource = {
  id: number;
  name: string;
  access_level: string;
  access_capabilities: AccessCapabilities | null;
  access_evidence_summary?: AccessEvidenceSummary | null;
  remark: string | null;
  share_type: string;
  resource_type?: string | null;
  provider?: string | null;
  provider_resource_id?: string | null;
  web_url?: string | null;
  metadata?: ProviderMetadata | null;
  exposure?: string | null;
  exposure_evidence?: ProviderMetadata | null;
};
export type Item = {
  id: number;
  path: string;
  is_dir: boolean;
  resource_id?: number;
  name?: string;
  size_bytes?: number | null;
  mtime?: string | null;
  provider?: string | null;
  provider_item_id?: string | null;
  provider_parent_id?: string | null;
  web_url?: string | null;
  mime_type?: string | null;
  deleted?: boolean;
  metadata?: ProviderMetadata | null;
  exposure?: string | null;
  exposure_evidence?: ProviderMetadata | null;
  resource_name?: string | null;
  resource_type?: string | null;
  share_type?: string | null;
  provider_resource_id?: string | null;
  endpoint_key?: string | null;
  hostname?: string | null;
  endpoint_metadata?: ProviderMetadata | null;
};
export type SavedQuery = {
  id: string;
  label: string;
  q: string;
  ext: string;
  provider: string;
  exposure: string;
  includeDeleted: boolean;
};
export type RunDiffShare = {
  endpoint_key: string;
  hostname: string | null;
  ip: string | null;
  share_name: string;
  share_type: string;
  provider_resource_id?: string;
  access_level: string | null;
  item_count: number;
};
export type RunDiffChurn = Omit<RunDiffShare, "item_count"> & {
  added_items: number;
  removed_items: number;
  added_examples: string[];
  removed_examples: string[];
  access_level_changed?: boolean;
  previous_access_level?: string | null;
  moved_items?: number;
  moved_examples?: Array<
    string | { from_path?: string; to_path?: string; path?: string; provider_item_id?: string }
  >;
};
export type RunDiffResult = {
  current_run: {
    id: string;
    name: string;
    created_at: string | null;
    status: string;
    collection_context?: CollectionContext | null;
  };
  baseline_run: {
    id: string;
    name: string;
    created_at: string | null;
    status: string;
    collection_context?: CollectionContext | null;
  } | null;
  summary: {
    new_shares: number;
    disappeared_shares: number;
    changed_shares: number;
    added_items: number;
    removed_items: number;
    moved_items?: number;
  };
  new_shares: RunDiffShare[];
  disappeared_shares: RunDiffShare[];
  item_churn: RunDiffChurn[];
  comparison_compatibility?: {
    compatible: boolean;
    warning: string | null;
    mismatched_fields: string[];
  };
  truncation?: {
    detail_limit: number;
    truncated: boolean;
    sections: {
      new_shares: boolean;
      disappeared_shares: boolean;
      item_churn: boolean;
    };
  };
};
export type RunIssueSeverity = "all" | "error" | "warn";
export type RunIssue = {
  id: number;
  category?: Exclude<DiagnosticCategory, "all">;
  severity: Exclude<RunIssueSeverity, "all">;
  code: string;
  message: string;
  endpoint_key: string | null;
  resource_name: string | null;
  path: string | null;
  created_at: string;
};
export type RunDetailTab = "overview" | "issues" | "diff" | "explore" | "search";
