import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { RunCoverage } from "@/components/run-coverage";
import { StatePanel } from "@/components/state-panel";
import { StatusBanner } from "@/components/status-banner";
import { apiFetch } from "@/lib/api";
import { canCreateMaterializedComparison, comparisonRunLabel } from "@/lib/comparisons";
import { coverageCount, coverageDimension, type SourceHistory } from "@/lib/coverage";
import { formatMonitoringTimestamp, humanizeMonitoringValue } from "@/lib/monitoring";
import { useLatestQuery } from "@/lib/use-latest-query";

type SelectedRun = { id: string; name: string; status: string; source_id: string | null };

export function SourceHistoryPage() {
  const { projectId = "", sourceId = "" } = useParams<{ projectId: string; sourceId: string }>();
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const cursor = params.get("cursor");
  const baseline = params.get("baseline") || "";
  const current = params.get("current") || "";
  const [cursorHistory, setCursorHistory] = useState<Array<string | null>>(() => cursor ? [null] : []);
  const [reload, setReload] = useState(0);
  const history = useLatestQuery<(SourceHistory & { request_key: string }) | null>(null);
  const source = useLatestQuery<{ id: string; display_name: string } | null>(null);
  const permission = useLatestQuery<{ role: string } | null>(null);
  const selection = useLatestQuery<{ baseline: SelectedRun; current: SelectedRun } | null>(null);
  const [creating, setCreating] = useState(false);
  const creatingRef = useRef(false);
  const creationSequence = useRef(0);
  const [creationError, setCreationError] = useState<string | null>(null);
  const base = `/projects/${encodeURIComponent(projectId)}`;
  const historyRequestKey = JSON.stringify([projectId, sourceId, cursor]);

  useEffect(() => {
    setCreating(false);
    return () => { creationSequence.current += 1; creatingRef.current = false; };
  }, [base, sourceId]);

  useEffect(() => {
    void source.run((signal) => apiFetch(`${base}/sources/${encodeURIComponent(sourceId)}`, { signal }));
    void permission.run((signal) => apiFetch(`${base}/my-role`, { signal }));
    return () => { source.cancel(); permission.cancel(); };
  }, [base, sourceId, reload]);

  useEffect(() => {
    const query = new URLSearchParams({ limit: "50" });
    if (cursor) query.set("cursor", cursor);
    void history.run(async (signal) => {
      const response = await apiFetch(`${base}/sources/${encodeURIComponent(sourceId)}/history?${query}`, { signal });
      if (response?.source_id !== sourceId || !Array.isArray(response.items)) throw new Error("History response did not match this source.");
      return { ...response, request_key: historyRequestKey };
    });
    return history.cancel;
  }, [base, sourceId, cursor, reload]);

  useEffect(() => {
    setCreationError(null);
    selection.reset(null);
    if (!baseline || !current || baseline === current) return;
    void selection.run(async (signal) => {
      const [before, after] = await Promise.all([
        apiFetch(`${base}/sources/${encodeURIComponent(sourceId)}/runs/${encodeURIComponent(baseline)}`, { signal }),
        apiFetch(`${base}/sources/${encodeURIComponent(sourceId)}/runs/${encodeURIComponent(current)}`, { signal }),
      ]);
      if (before?.id !== baseline || after?.id !== current || before?.source_id !== sourceId || after?.source_id !== sourceId) throw new Error("The selected runs do not belong to this retained source history.");
      if (before.status !== "COMPLETE" || after.status !== "COMPLETE") throw new Error("Both selected runs must have completed ingestion before comparison.");
      return { baseline: before as SelectedRun, current: after as SelectedRun };
    });
    return selection.cancel;
  }, [base, sourceId, baseline, current, reload]);

  function selectRun(side: "baseline" | "current", id: string) {
    setParams((previous) => { const next = new URLSearchParams(previous); next.set(side, id); return next; }, { replace: true });
  }

  const canCreate = canCreateMaterializedComparison(permission.data?.role, permission.state.status);
  const selectionConfirmed = selection.state.status === "ready" && selection.data?.baseline.id === baseline && selection.data?.current.id === current
    && selection.data.baseline.source_id === sourceId && selection.data.current.source_id === sourceId;
  async function createComparison() {
    if (!canCreate || !selectionConfirmed || creatingRef.current) return;
    creatingRef.current = true;
    const requestSequence = ++creationSequence.current;
    setCreating(true);
    setCreationError(null);
    try {
      const result = await apiFetch(`${base}/comparisons`, { method: "POST", body: JSON.stringify({ baseline_run_id: baseline, current_run_id: current }) });
      if (creationSequence.current !== requestSequence) return;
      if (typeof result?.id !== "string" || !result.id) throw new Error("Comparison response did not include an identifier. Check comparison history before retrying.");
      navigate(`${base}/comparisons/${encodeURIComponent(result.id)}`);
    } catch (error) {
      if (creationSequence.current === requestSequence) setCreationError(error instanceof Error ? error.message : "Comparison could not be requested. Inspect history before retrying.");
    } finally {
      if (creationSequence.current === requestSequence) { creatingRef.current = false; setCreating(false); }
    }
  }

  const busy = history.state.status === "idle" || history.state.status === "loading" || history.state.status === "refreshing";
  const confirmed = history.state.status === "ready" && history.data?.source_id === sourceId && history.data.request_key === historyRequestKey;
  const rows = confirmed ? history.data?.items || [] : [];
  return <section className="monitoring-workspace">
    <header className="monitoring-page-header"><div><nav aria-label="Breadcrumb"><Link to={`${base}/sources?${new URLSearchParams({ source: sourceId })}`}>Sources</Link> / Collection history</nav><h1>{source.state.status === "ready" && source.data?.id === sourceId ? source.data.display_name : "Source"} collection history</h1><span>Retained source-linked runs, newest first. Dates describe when runs were created, not when collection occurred.</span></div><button className="inventory-button-secondary" disabled={busy} onClick={() => setReload((value) => value + 1)} type="button">Refresh history</button></header>
    <StatusBanner title="Retained evidence scope"><p>Deleted runs and attempts that were never associated with this source are absent. An empty history does not establish that collection never occurred. Current source health and cadence are not historical measurements.</p>{history.data?.limitations?.length ? <ul className="mt-2 list-disc pl-5">{history.data.limitations.map((limitation) => <li key={limitation}>{limitation}</li>)}</ul> : null}</StatusBanner>
    {source.state.error ? <StatusBanner title="Source name unavailable"><p>{source.state.error} The source identifier remains {sourceId}.</p></StatusBanner> : null}

    <section aria-labelledby="history-comparison-title" className="workspace-card space-y-3">
      <h2 className="text-lg font-semibold" id="history-comparison-title">Compare collected evidence</h2>
      <p className="text-sm">Select distinct baseline and current runs below. Completed ingestion can still contain partial collection; the comparison records each dimension’s limitations.</p>
      <div className="flex flex-wrap gap-4 text-sm"><p><strong>Baseline:</strong> {selectionConfirmed ? selection.data?.baseline.name : baseline || "Not selected"}</p><p><strong>Current:</strong> {selectionConfirmed ? selection.data?.current.name : current || "Not selected"}</p></div>
      {baseline && baseline === current ? <StatusBanner tone="warning" title="Choose two different runs"><p>Baseline and current must refer to separate snapshots.</p></StatusBanner> : null}
      {selection.state.error ? <StatusBanner tone="error" title="Selected runs unavailable"><p>{selection.state.error} Refresh history or select retained runs.</p></StatusBanner> : null}
      {permission.state.error ? <StatusBanner tone="warning" title="Comparison permissions unavailable"><p>{permission.state.error} Refresh history to retry the permission check.</p></StatusBanner> : permission.state.status === "ready" && !canCreate ? <p className="text-sm text-slate-500">Operators and project administrators can create comparisons. Existing comparison evidence remains available below.</p> : null}
      <div className="flex flex-wrap gap-2"><button className="inventory-button-primary" disabled={!canCreate || !selectionConfirmed || creating} onClick={() => void createComparison()} type="button">{creating ? "Requesting comparison…" : "Create or open comparison"}</button><Link className="inventory-button-secondary" to={`${base}/changes?${new URLSearchParams({ source: sourceId })}`}>Source comparison history</Link></div>
      {creationError ? <StatusBanner tone="error" title="Comparison request unavailable"><p>{creationError}</p></StatusBanner> : null}
    </section>

    <section aria-busy={busy} aria-labelledby="retained-runs-title" className="monitoring-queue">
      <header className="monitoring-queue-header"><div><h2 id="retained-runs-title">Retained collection history</h2><p>Inventory counts describe observed scope. A decrease alone does not prove deletion or reduced access.</p></div><span>{history.data?.generated_at ? `Retrieved ${formatMonitoringTimestamp(history.data.generated_at)}` : "Not loaded"}</span></header>
      {history.state.error ? <StatePanel title="Collection history unavailable" description={`${history.state.error} Previous results are not shown as current history.`} tone="error" actions={<button className="inventory-button-primary" onClick={() => setReload((value) => value + 1)} type="button">Retry history</button>} /> : null}
      {busy ? <p className="p-4" role="status">Loading retained collection history…</p> : null}
      {confirmed && rows.length === 0 ? <StatePanel title="No retained runs in view" description="No retained source-linked runs are available on this page. Deleted or unassociated attempts cannot be reconstructed here." /> : null}
      {confirmed && rows.length > 0 ? <div className="monitoring-table-scroll"><table className="monitoring-table"><caption className="sr-only">Retained runs and recorded coverage for this source</caption><thead><tr><th>Run / created</th><th>Coverage dimensions</th><th>Observed inventory</th><th>Diagnostics</th><th>Comparison</th><th>Selection / evidence</th></tr></thead><tbody>{rows.map(({ run, comparison }) => <tr key={run.id}>
        <td><Link to={`${base}/runs/${encodeURIComponent(run.id)}`}>{run.name}</Link><small>{formatMonitoringTimestamp(run.created_at)}</small><small>{run.status}{run.counts_provisional ? " · provisional counts" : ""}</small></td>
        <td><strong>{humanizeMonitoringValue(run.coverage?.state)}</strong><small>Structure: {coverageDimension(run.coverage?.structural_complete)}</small><small>Content: {run.coverage?.files_included === false ? "Not collected" : coverageDimension(run.coverage?.content_complete)}</small><small>Permissions: {run.coverage?.permissions_assessed === false ? "Not assessed" : coverageDimension(run.coverage?.permissions_complete)}</small></td>
        <td><small>Endpoints {coverageCount(run.counts?.endpoints)}</small><small>Resources {coverageCount(run.counts?.resources)}</small><small>Items {coverageCount(run.counts?.items)}</small></td>
        <td><Link to={`${base}/runs/${encodeURIComponent(run.id)}?view=issues`}>Issues {coverageCount(run.counts?.actionable_issues)}</Link><small><Link to={`${base}/runs/${encodeURIComponent(run.id)}?view=issues&category=connection_observation`}>Connections {coverageCount(run.counts?.connection_observations)}</Link></small></td>
        <td>{comparison ? <><Link to={`${base}/comparisons/${encodeURIComponent(comparison.id)}`}>{humanizeMonitoringValue(comparison.state)}</Link><small>Baseline: {comparisonRunLabel(comparison, "baseline")}</small></> : <span>No retained comparison</span>}</td>
        <td><div className="flex flex-wrap gap-2">{(["baseline", "current"] as const).map((side) => <label key={side}><input checked={(side === "baseline" ? baseline : current) === run.id} disabled={run.status !== "COMPLETE" || !canCreate || creating} name={side} onChange={() => selectRun(side, run.id)} type="radio" /> {side === "baseline" ? "Baseline" : "Current"} <span className="sr-only">{run.name}</span></label>)}</div><details className="mt-2"><summary className="cursor-pointer">Coverage reasons and context</summary><RunCoverage label="Recorded run coverage" projectId={projectId} run={run} /></details></td>
      </tr>)}</tbody></table></div> : null}
      <footer className="monitoring-pagination"><span>50 runs per page · newest first</span><nav aria-label="Source history pages"><button disabled={busy || cursorHistory.length === 0} onClick={() => { const previous = cursorHistory.at(-1); setCursorHistory((values) => values.slice(0, -1)); setParams((values) => { const next = new URLSearchParams(values); previous ? next.set("cursor", previous) : next.delete("cursor"); return next; }, { replace: true }); }} type="button">Previous</button><span>Page {cursorHistory.length + 1}</span><button disabled={!confirmed || !history.data?.next_cursor || busy} onClick={() => { setCursorHistory((values) => [...values, cursor]); setParams((values) => { const next = new URLSearchParams(values); next.set("cursor", history.data?.next_cursor || ""); return next; }, { replace: true }); }} type="button">Next</button></nav></footer>
    </section>
  </section>;
}
