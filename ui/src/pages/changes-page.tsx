import { useEffect, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";

import { StatePanel } from "@/components/state-panel";
import { StatusBanner } from "@/components/status-banner";
import { SourcePicker } from "@/components/source-picker";
import { apiFetch } from "@/lib/api";
import {
  comparisonErrorText,
  comparisonRunLabel,
  comparisonSummaryCounts,
  comparisonStateTone,
  type ComparisonState,
  type ProjectComparison,
} from "@/lib/comparisons";
import { formatMonitoringTimestamp, humanizeMonitoringValue, monitoringEvaluationIsActive, monitoringEvaluationState } from "@/lib/monitoring";

const PAGE_LIMIT = 50;
const COMPARISON_STATES: ComparisonState[] = ["queued", "running", "complete", "failed"];
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function normalizeState(value: string): ComparisonState | "" {
  return COMPARISON_STATES.includes(value as ComparisonState) ? value as ComparisonState : "";
}

function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}

function interpretationCopy(comparison: ProjectComparison): string {
  if (comparison.state === "queued") return "Waiting for comparison capacity";
  if (comparison.state === "running") return comparison.progress?.message || "Materializing resource and item changes";
  if (comparison.state === "failed") return comparisonErrorText(comparison.error) || "Comparison failed";
  if (comparison.algorithm_current !== true) return comparison.algorithm_warning || "Algorithm authority is unavailable. Recreate a legacy comparison before relying on its conclusions.";
  const findingsState = monitoringEvaluationState(comparison.summary?.findings_evaluation);
  if (findingsState === "degraded") return "Changes published; finding evaluation is degraded";
  if (findingsState === "queued" || findingsState === "retrying" || findingsState === "evaluating") {
    return "Changes published; finding evaluation is still running";
  }
  const compatibility = comparison.compatibility;
  if (!compatibility?.structural_interpretable) return "Structural conclusions are indeterminate";
  if (!compatibility.content_interpretable || !compatibility.access_interpretable) return "Some evidence dimensions are limited";
  return "Published comparison is interpretable within collected scope";
}

export function ChangesPage() {
  const { projectId } = useParams<{ projectId: string }>();
  const [searchParams, setSearchParams] = useSearchParams();
  const state = normalizeState(searchParams.get("state") || "");
  const sourceId = searchParams.get("source") || "";
  const cursor = searchParams.get("cursor") || null;
  const [cursorHistory, setCursorHistory] = useState<Array<string | null>>(() => cursor ? [null] : []);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [comparisons, setComparisons] = useState<ProjectComparison[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [lastLoadedAt, setLastLoadedAt] = useState<Date | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);
  const sourceIdInvalid = !!sourceId && !UUID_PATTERN.test(sourceId);

  function changeFilters(values: { state?: string; source?: string }) {
    setSearchParams((previous) => {
      const next = new URLSearchParams(previous);
      for (const [key, value] of Object.entries(values)) value ? next.set(key, value) : next.delete(key);
      next.delete("cursor");
      return next;
    });
    setCursorHistory([]);
  }

  function setCursor(value: string | null) {
    setSearchParams((previous) => {
      const next = new URLSearchParams(previous);
      value ? next.set("cursor", value) : next.delete("cursor");
      return next;
    });
  }

  useEffect(() => { setCursorHistory(cursor ? [null] : []); }, [projectId, sourceId, state]);

  useEffect(() => {
    if (!projectId) return;
    if (sourceIdInvalid) {
      setComparisons([]);
      setNextCursor(null);
      setLoading(false);
      setError(null);
      setLastLoadedAt(null);
      return;
    }
    const controller = new AbortController();
    const params = new URLSearchParams({ limit: String(PAGE_LIMIT) });
    if (state) params.set("state", state);
    if (sourceId.trim()) params.set("source_id", sourceId.trim());
    if (cursor) params.set("cursor", cursor);
    setLoading(true);
    setError(null);
    setComparisons([]);
    setNextCursor(null);
    setLastLoadedAt(null);
    apiFetch(`/projects/${encodeURIComponent(projectId)}/comparisons?${params.toString()}`, { signal: controller.signal })
      .then((data) => {
        if (controller.signal.aborted) return;
        if (!Array.isArray(data?.items)) throw new Error("Comparison history returned an invalid response.");
        setComparisons(data.items as ProjectComparison[]);
        setNextCursor(typeof data?.next_cursor === "string" ? data.next_cursor : null);
        setLastLoadedAt(new Date());
      })
      .catch((caught) => {
        if (!controller.signal.aborted && !isAbortError(caught)) setError(caught instanceof Error ? caught.message : "Comparison history could not be loaded.");
      })
      .finally(() => !controller.signal.aborted && setLoading(false));
    return () => controller.abort();
  }, [cursor, projectId, reloadNonce, sourceId, sourceIdInvalid, state]);

  const activeWorkflowVisible = comparisons.some((comparison) => (
    comparison.state === "queued"
    || comparison.state === "running"
    || monitoringEvaluationIsActive(comparison.summary?.findings_evaluation)
  ));
  useEffect(() => {
    if (!activeWorkflowVisible || loading || sourceIdInvalid) return;
    const timer = window.setTimeout(
      () => setReloadNonce((value) => value + 1),
      error ? 15_000 : 5_000,
    );
    return () => window.clearTimeout(timer);
  }, [activeWorkflowVisible, error, loading, sourceIdInvalid]);

  return (
    <section className="monitoring-workspace">
      <header className="monitoring-page-header">
        <div><p>Continuous monitoring</p><h1>Changes</h1><span>Review durable comparison history and open resource- or item-level change evidence without returning to individual runs.</span></div>
        <div className="monitoring-freshness"><strong>{lastLoadedAt ? `Updated ${lastLoadedAt.toLocaleTimeString()}` : "Not loaded"}</strong><span>Server-filtered · newest first</span></div>
      </header>

      <section aria-label="Comparison filters" className="monitoring-filter-bar">
        <label>State<select onChange={(event) => changeFilters({ state: normalizeState(event.target.value) })} value={state}><option value="">All states</option>{COMPARISON_STATES.map((value) => <option key={value} value={value}>{humanizeMonitoringValue(value)}</option>)}</select></label>
        {projectId ? <SourcePicker key={projectId} onChange={(source) => changeFilters({ source })} projectId={projectId} value={sourceId} /> : null}
        {(state || sourceId) ? <button className="inventory-button-secondary" onClick={() => changeFilters({ state: "", source: "" })} type="button">Clear filters</button> : null}
        <button className="inventory-button-secondary" disabled={loading} onClick={() => setReloadNonce((value) => value + 1)} type="button">{loading ? "Refreshing…" : "Refresh"}</button>
      </section>

      {sourceIdInvalid ? <StatusBanner tone="warning" title="Source filter is invalid"><p>Choose a source or clear this saved filter. No comparison request is sent for an invalid identifier.</p></StatusBanner> : sourceId ? <StatusBanner title="Source-scoped history"><p>Showing comparisons registered to the selected source. <Link className="underline" to={`/projects/${projectId}/sources/${sourceId}/history`}>Review retained coverage history and choose comparison runs</Link>.</p></StatusBanner> : null}

      <section aria-busy={loading} aria-labelledby="comparison-history-title" className="monitoring-queue">
        <header className="monitoring-queue-header"><div><h2 id="comparison-history-title">Comparison history</h2><p>Each row is a durable comparison identity; completed evidence is immutable, while a failed identity can be explicitly retried and rebuilt.</p></div><span>Page {cursorHistory.length + 1}</span></header>
        {error ? <StatePanel actions={<button className="inventory-button-primary" onClick={() => setReloadNonce((value) => value + 1)} type="button">Retry history</button>} description={`${error} Previously opened comparisons remain addressable by URL.`} title="Comparison history unavailable" tone="error" /> : null}
        {loading ? <div aria-label="Loading comparisons" className="inventory-skeleton" role="status">{Array.from({ length: 8 }, (_, index) => <span key={index} />)}</div> : null}
        {!sourceIdInvalid && !loading && !error && comparisons.length === 0 ? <StatePanel description={state || sourceId ? "No comparisons match the current server-side filters." : "No materialized comparisons exist yet. A comparable successful run can be evaluated against its previous source baseline."} title="No comparisons in view" /> : null}
        {!loading && !error && comparisons.length > 0 ? (
          <div className="monitoring-table-scroll">
            <table className="monitoring-table comparison-history-table">
              <caption className="sr-only">Materialized project comparisons</caption>
              <thead><tr><th>State</th><th>Baseline</th><th>Current</th><th>Resource changes</th><th>Interpretation</th><th>Created</th><th><span className="sr-only">Action</span></th></tr></thead>
              <tbody>{comparisons.map((comparison) => {
                const counts = comparisonSummaryCounts(comparison.summary);
                return <tr key={comparison.id}><td><span className={`comparison-state is-${comparisonStateTone(comparison.state)}`}>{humanizeMonitoringValue(comparison.state)}</span></td><td><strong>{comparisonRunLabel(comparison, "baseline")}</strong><small>{formatMonitoringTimestamp(comparison.baseline_run?.created_at)}</small></td><td><strong>{comparisonRunLabel(comparison, "current")}</strong><small>{formatMonitoringTimestamp(comparison.current_run?.created_at)}</small></td><td>{comparison.state === "complete" && counts.published ? <div className="monitoring-change-counts"><span><strong>{counts.appeared.toLocaleString()}</strong> appeared</span><span><strong>{counts.disappeared.toLocaleString()}</strong> disappeared</span><span><strong>{counts.changed.toLocaleString()}</strong> changed</span><span><strong>{counts.indeterminate.toLocaleString()}</strong> indeterminate</span></div> : <span>Not published</span>}</td><td><p className="monitoring-interpretation">{interpretationCopy(comparison)}</p>{comparison.compatibility?.reasons?.length ? <small>{comparison.compatibility.reasons.length.toLocaleString()} recorded limitation{comparison.compatibility.reasons.length === 1 ? "" : "s"}</small> : null}</td><td>{formatMonitoringTimestamp(comparison.created_at)}</td><td><Link className="inventory-button-primary" to={`/projects/${projectId}/comparisons/${comparison.id}`}>{comparison.state === "complete" ? "Inspect changes" : "Open status"}</Link></td></tr>;
              })}</tbody>
            </table>
          </div>
        ) : null}
        <footer className="monitoring-pagination"><span>{comparisons.length.toLocaleString()} comparison{comparisons.length === 1 ? "" : "s"} loaded on this page.</span><nav aria-label="Comparison history pages"><button disabled={cursorHistory.length === 0 || loading} onClick={() => { const previous = cursorHistory[cursorHistory.length - 1] ?? null; setCursorHistory((values) => values.slice(0, -1)); setCursor(previous); }} type="button">Previous</button><strong aria-current="page">{cursorHistory.length + 1}</strong><button disabled={!nextCursor || loading} onClick={() => { setCursorHistory((values) => [...values, cursor]); setCursor(nextCursor); }} type="button">Next</button></nav></footer>
      </section>
    </section>
  );
}
