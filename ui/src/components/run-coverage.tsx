import { Link } from "react-router-dom";

import { coverageCount, coverageDimension, type RunCoverageSnapshot } from "@/lib/coverage";
import { formatMonitoringTimestamp, humanizeMonitoringValue } from "@/lib/monitoring";

export function RunCoverage({ run, label, projectId }: { run: RunCoverageSnapshot | null; label: string; projectId: string }) {
  if (!run) return <section className="comparison-snapshot"><h3>{label}</h3><p>Retained run evidence is unavailable. No coverage conclusion can be made for this side.</p></section>;
  const coverage = run.coverage;
  return <section className="comparison-snapshot">
    <header><h3>{label}</h3><Link to={`/projects/${encodeURIComponent(projectId)}/runs/${encodeURIComponent(run.id)}`}>Open run evidence</Link></header>
    <p className="font-semibold">{run.name}</p>
    <p className="text-xs text-slate-500">Run created {formatMonitoringTimestamp(run.created_at)} · {run.status}</p>
    <dl>
      <div><dt>Coverage</dt><dd>{humanizeMonitoringValue(coverage?.state)}</dd></div>
      <div><dt>Structure</dt><dd>{coverageDimension(coverage?.structural_complete)}</dd></div>
      <div><dt>Content</dt><dd>{coverage?.files_included === false ? "Not collected" : coverageDimension(coverage?.content_complete)}</dd></div>
      <div><dt>Files included</dt><dd>{coverage?.files_included === true ? "Yes" : coverage?.files_included === false ? "No" : "Unknown"}</dd></div>
      <div><dt>Provider permissions</dt><dd>{coverage?.permissions_assessed === false ? "Not assessed" : coverageDimension(coverage?.permissions_complete)}</dd></div>
      <div><dt>Endpoints / resources / items</dt><dd>{coverageCount(run.counts?.endpoints)} / {coverageCount(run.counts?.resources)} / {coverageCount(run.counts?.items)}</dd></div>
      <div><dt>Collection issues</dt><dd>{coverageCount(run.counts?.actionable_issues)}</dd></div>
      <div><dt>Connection observations</dt><dd>{coverageCount(run.counts?.connection_observations)}</dd></div>
    </dl>
    {run.counts_provisional ? <p className="mt-2 text-sm">Inventory counts are provisional while ingest is unfinished.</p> : null}
    {[...(coverage?.reasons || []), ...(run.limitations || [])].length > 0 ? <ul className="mt-2 list-disc pl-5 text-sm">{Array.from(new Set([...(coverage?.reasons || []), ...(run.limitations || [])])).map((reason) => <li key={reason}>{reason}</li>)}</ul> : null}
    <details className="mt-3"><summary className="cursor-pointer text-sm font-semibold">Recorded collection context</summary><pre className="monitoring-json-view">{JSON.stringify(run.context || {}, null, 2)}</pre></details>
  </section>;
}
