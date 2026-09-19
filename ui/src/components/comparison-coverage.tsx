import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { RunCoverage } from "@/components/run-coverage";
import { StatePanel } from "@/components/state-panel";
import { StatusBanner } from "@/components/status-banner";
import { apiFetch } from "@/lib/api";
import { coverageCount, sourceHistoryPath, type ComparisonCoverage as Coverage } from "@/lib/coverage";
import { useLatestQuery } from "@/lib/use-latest-query";

export function ComparisonCoverage({ projectId, comparisonId, revision }: { projectId: string; comparisonId: string; revision?: string | null }) {
  const query = useLatestQuery<Coverage | null>(null);
  const [reload, setReload] = useState(0);
  useEffect(() => {
    void query.run(async (signal) => {
      const result = await apiFetch(`/projects/${encodeURIComponent(projectId)}/comparisons/${encodeURIComponent(comparisonId)}/coverage`, { signal });
      if (result?.comparison_id !== comparisonId) throw new Error("Coverage response did not match this comparison.");
      return result as Coverage;
    });
    return query.cancel;
  }, [projectId, comparisonId, revision, reload]);
  const data = query.state.status === "ready" && query.data?.comparison_id === comparisonId ? query.data : null;
  return <section aria-labelledby="comparison-coverage-title" className="workspace-card space-y-3">
    <div className="flex flex-wrap items-center justify-between gap-3"><h2 className="text-lg font-semibold" id="comparison-coverage-title">Collection coverage and observed counts</h2>{data?.source_id ? <Link className="inventory-button-secondary" to={sourceHistoryPath(projectId, data.source_id)}>Source collection history</Link> : null}</div>
    {query.state.error ? <StatePanel title="Comparison coverage unavailable" description={`${query.state.error} Coverage and count deltas are unavailable; retained change evidence can still be inspected separately.`} tone="error" actions={<button className="inventory-button-secondary" onClick={() => setReload((value) => value + 1)} type="button">Retry coverage</button>} /> : !data ? <p role="status">Loading recorded coverage…</p> : <>
      <p className="text-sm">Counts describe observed inventory. Differences alone do not establish deletion, a permission change, or a change in risk. Run creation dates can differ from collection dates.</p>
      {!data.conclusions_available ? <StatusBanner title="Conclusions are unavailable"><p>Comparison state, algorithm, or collection coverage limits prevent current authoritative conclusions. Coverage below describes retained evidence only.</p></StatusBanner> : null}
      <div className="comparison-snapshot-grid"><RunCoverage label="Baseline coverage" projectId={projectId} run={data.baseline} /><RunCoverage label="Current coverage" projectId={projectId} run={data.current} /></div>
      <dl className="monitoring-evidence-facts">{(["endpoints", "resources", "items"] as const).map((field) => { const value = data.observed_count_deltas?.[field]; return <div key={field}><dt>Observed {field} delta</dt><dd>{typeof value === "number" && value > 0 ? "+" : ""}{coverageCount(value)}</dd></div>; })}</dl>
      {data.limitations?.length ? <StatusBanner title="Coverage limitations"><ul className="list-disc pl-5">{data.limitations.map((limitation) => <li key={limitation}>{limitation}</li>)}</ul></StatusBanner> : null}
    </>}
  </section>;
}
