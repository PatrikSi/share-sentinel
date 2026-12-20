import type { CollectionContext } from "@/lib/provider-context";
import type { RunSummary } from "@/lib/run-diagnostics";

export type RunProgress = {
  line_offset?: number;
  last_error?: string;
  attempt_count?: number;
  next_retry_at?: string;
  [key: string]: unknown;
};

export type Run = {
  id: string;
  name: string;
  description: string | null;
  status: string;
  created_at: string;
  artifact_size: number | null;
  ingest_progress: RunProgress;
  summary: RunSummary;
  collection_context?: CollectionContext | null;
};

export type ProjectStats = {
  runs_total: number;
  runs_complete: number;
  runs_ingesting: number;
  scope_runs: number;
  endpoints: number;
  shares: number;
  items: number | null;
  files: number | null;
  directories: number | null;
  file_types: number | null;
  unique_hosts: number;
  latest_run_at: string | null;
  coverage?: {
    state: "complete" | "partial" | "degraded" | "unavailable";
    missing_aggregate_runs: number;
    ingesting_runs: number;
    counts_available: boolean;
    extensions_complete: boolean;
    reason_codes: string[];
  };
};

export type ExtensionStat = {
  ext: string;
  count: number;
};

