import { useEffect, useState } from "react";

import { apiFetch } from "@/lib/api";

type RunActivityEvent = {
  id: number;
  ts: string;
  action: string;
  object_type: string;
  object_id: string;
  metadata: Record<string, unknown>;
};

type ActivityState = { key: string; events: RunActivityEvent[]; loading: boolean; error: string | null };

function activityTitle(action: string): string {
  switch (action) {
    case "RUN_CREATED":
      return "Run created";
    case "ARTIFACT_UPLOADED":
      return "Artifact uploaded";
    case "INGEST_QUEUED":
      return "Ingest queued";
    case "INGEST_QUEUE_FALLBACK":
      return "Ingest queued via fallback";
    case "INGEST_STARTED":
      return "Worker started ingest";
    case "INGEST_PAUSED":
      return "Worker paused ingest safely";
    case "INGEST_RETRY_SCHEDULED":
      return "Ingest retry scheduled";
    case "INGEST_COMPLETED":
      return "Worker completed ingest";
    case "INGEST_FAILED":
      return "Worker failed ingest";
    default:
      return action.replaceAll("_", " ").toLowerCase();
  }
}

function activityDetail(event: RunActivityEvent, formatBytes: (value: number) => string): string {
  if (event.action === "ARTIFACT_UPLOADED") {
    const size = typeof event.metadata.size === "number" ? event.metadata.size : Number(event.metadata.size || 0);
    const contentType = typeof event.metadata.content_type === "string" ? event.metadata.content_type : "unknown type";
    return `Stored ${formatBytes(size)} as ${contentType}.`;
  }

  if (event.action === "INGEST_STARTED") {
    const resumeFromLine = Number(event.metadata.resume_from_line || 0);
    const worker = typeof event.metadata.worker === "string" ? event.metadata.worker : "worker";
    return `${worker} started from line ${resumeFromLine.toLocaleString()}.`;
  }

  if (event.action === "INGEST_COMPLETED") {
    const counts = (event.metadata.counts || {}) as Record<string, unknown>;
    const lineOffset = Number(event.metadata.line_offset || 0);
    const diagnostics = typeof counts.actionable_issues === "number" && typeof counts.connection_observations === "number"
      ? `${counts.actionable_issues.toLocaleString()} collection issues and ${counts.connection_observations.toLocaleString()} connection observations`
      : `${Number(counts.errors || 0).toLocaleString()} diagnostic records`;
    return `Finished at line ${lineOffset.toLocaleString()} with ${Number(counts.endpoints || 0).toLocaleString()} sources, ${Number(counts.resources || 0).toLocaleString()} resources, ${Number(counts.items || 0).toLocaleString()} items, and ${diagnostics}.`;
  }

  if (event.action === "INGEST_PAUSED") {
    const lineOffset = Number(event.metadata.line_offset || 0);
    const worker = typeof event.metadata.worker === "string" ? event.metadata.worker : "worker";
    return `${worker} checkpointed at line ${lineOffset.toLocaleString()} during shutdown. Another worker can resume the run.`;
  }

  if (event.action === "INGEST_FAILED") {
    return typeof event.metadata.error === "string" ? event.metadata.error : "The worker reported a failure.";
  }

  if (event.action === "INGEST_RETRY_SCHEDULED") {
    const attempt = Number(event.metadata.attempt_count || 0);
    const nextRetryAt = typeof event.metadata.next_retry_at === "string" ? event.metadata.next_retry_at : null;
    const error = typeof event.metadata.error === "string" ? event.metadata.error : "The previous ingest attempt failed.";
    const parsedRetry = nextRetryAt ? new Date(nextRetryAt) : null;
    const retryLabel = parsedRetry && !Number.isNaN(parsedRetry.getTime()) ? parsedRetry.toLocaleString() : "the scheduled retry time";
    return `${error} Retry attempt ${Math.max(1, attempt + 1)} is scheduled for ${retryLabel}.`;
  }

  if (event.action === "INGEST_QUEUED" || event.action === "INGEST_QUEUE_FALLBACK") {
    return "The artifact has been handed off to the background worker queue.";
  }

  if (event.action === "RUN_CREATED") {
    return "The run record was created and is ready for artifact upload.";
  }

  return "Recorded run activity.";
}

export function RunActivityPanel({ projectId, runId, status, errorCount, reloadNonce, formatBytes }: {
  projectId: string | undefined;
  runId: string | undefined;
  status: string | undefined;
  errorCount: number | undefined;
  reloadNonce: number;
  formatBytes: (value: number) => string;
}) {
  const key = `${projectId || ""}:${runId || ""}`;
  const [state, setState] = useState<ActivityState>({ key: "", events: [], loading: false, error: null });
  useEffect(() => {
    // Metadata owns the first read; its arrival must not issue a second,
    // competing activity request for the same initial view.
    if (!projectId || !runId || !status) return;
    const controller = new AbortController();
    setState((current) => ({ key, events: current.key === key ? current.events : [], loading: true, error: null }));
    apiFetch(`/projects/${encodeURIComponent(projectId)}/runs/${encodeURIComponent(runId)}/activity?limit=12`, { signal: controller.signal })
      .then((data) => {
        if (!Array.isArray(data?.items) || data.items.length > 12) throw new Error("Run activity returned an invalid response.");
        if (!controller.signal.aborted) setState({ key, events: data.items as RunActivityEvent[], loading: false, error: null });
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setState((current) => ({ ...current, loading: false, error: error instanceof Error ? error.message : "Run activity could not be loaded." }));
      });
    return () => controller.abort();
  }, [projectId, runId, key, status, errorCount, reloadNonce]);
  const current = state.key === key ? state : null;
  const activityEvents = current?.events || [];
  const activityLoading = current?.loading || !status;
  const activityError = current?.error || null;
  return (
              <div className="rounded-2xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-slate-900/80">
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-slate-500">Run Activity</p>
                    <p className="mt-1 text-sm text-slate-600 dark:text-slate-300">Collector lifecycle and worker checkpoints for this run.</p>
                  </div>
                  {activityLoading ? <span className="text-xs text-slate-500">Refreshing...</span> : null}
                </div>
                {activityError ? <p className="mt-3 text-sm text-rose-700 dark:text-rose-300">{activityError}</p> : null}
                {activityEvents.length > 0 ? (
                  <ol className="mt-4 space-y-3">
                    {activityEvents.map((event) => (
                      <li className="border-l-2 border-slate-300 pl-4 dark:border-slate-700" key={event.id}>
                        <div className="flex flex-wrap items-center gap-2">
                          <p className="text-sm font-semibold">{activityTitle(event.action)}</p>
                          <span className="text-xs text-slate-500">{new Date(event.ts).toLocaleString()}</span>
                        </div>
                        <p className="mt-1 text-sm text-slate-600 dark:text-slate-300">{activityDetail(event, formatBytes)}</p>
                      </li>
                    ))}
                  </ol>
                ) : !activityLoading ? (
                  <p className="mt-3 text-sm text-slate-500">No run activity is available yet.</p>
                ) : null}
              </div>
  );
}
