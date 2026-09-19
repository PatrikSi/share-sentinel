import { Fragment, useEffect, useRef, useState } from "react";
import { Link, useNavigationType, useSearchParams } from "react-router-dom";

import { ProviderBadge } from "@/components/provider-context";
import { SnapshotFieldDiff, ITEM_DIFF_FIELDS } from "@/components/snapshot-field-diff";
import { StatePanel } from "@/components/state-panel";
import { StatusBanner } from "@/components/status-banner";
import { apiFetch } from "@/lib/api";
import { type ItemChangePage, type ItemChangeType, type ItemComparisonSnapshot } from "@/lib/comparisons";
import { humanizeEvidenceValue } from "@/lib/access-evidence";
import { useLatestQuery } from "@/lib/use-latest-query";
import { parseInventoryQuery, quoteInventoryQueryLiteral } from "@/lib/inventory-query";

const PAGE_LIMIT = 100;
const ITEM_CHANGE_TYPES: ItemChangeType[] = ["added", "removed", "moved", "renamed", "metadata_changed", "permission_changed", "indeterminate"];

function normalizeType(value: string | null): ItemChangeType | "" {
  return ITEM_CHANGE_TYPES.includes(value as ItemChangeType) ? value as ItemChangeType : "";
}

function itemPath(snapshot: ItemComparisonSnapshot | null | undefined): string {
  return snapshot ? snapshot.path || snapshot.name || "Path not recorded" : "No snapshot recorded";
}

export function itemInventoryLink(projectId: string, runId: string | null | undefined, snapshot: ItemComparisonSnapshot | null | undefined): string | null {
  if (!runId || !snapshot?.path || !snapshot.resource_id || !snapshot.resource_name || !snapshot.endpoint_key) return null;
  const values = [snapshot.endpoint_key, snapshot.resource_name, snapshot.path];
  const queryDsl = `endpoint = ${quoteInventoryQueryLiteral(values[0])} AND share = ${quoteInventoryQueryLiteral(values[1])} AND path = ${quoteInventoryQueryLiteral(values[2])}`;
  try {
    if (!parseInventoryQuery(queryDsl)[0]?.every((clause, index) => clause.value === values[index])) return null;
  } catch { return null; }
  const params = new URLSearchParams({ tab: "items", runs: runId, queryDsl, includeDeleted: "1", evidenceRun: runId, evidenceResource: String(snapshot.resource_id) });
  return `/projects/${encodeURIComponent(projectId)}/inventory?${params}`;
}

export function ComparisonItemChanges({ projectId, comparisonId, baselineRunId, currentRunId }: { projectId: string; comparisonId: string; baselineRunId?: string | null; currentRunId?: string | null }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const navigationType = useNavigationType();
  const lastSearch = useRef(searchParams.toString());
  const navigationChanged = lastSearch.current !== searchParams.toString();
  const [changeType, setChangeType] = useState<ItemChangeType | "">(() => normalizeType(searchParams.get("itemType")));
  const [query, setQuery] = useState(() => searchParams.get("itemQ") || "");
  const [debouncedQuery, setDebouncedQuery] = useState(query);
  const [cursor, setCursor] = useState<string | null>(() => searchParams.get("itemCursor"));
  const [cursorHistory, setCursorHistory] = useState<Array<string | null>>(() => cursor ? [null] : []);
  const resourceChange = searchParams.get("resourceChange") || "";
  const selectedId = searchParams.get("itemChange") || "";
  const resourceInvalid = !!resourceChange && (!/^\d+$/.test(resourceChange) || !Number.isSafeInteger(Number(resourceChange)) || Number(resourceChange) <= 0);
  const result = useLatestQuery<{ key: string; page: ItemChangePage } | null>(null);
  const [reload, setReload] = useState(0);
  const requestKey = JSON.stringify([projectId, comparisonId, changeType, debouncedQuery, cursor, resourceChange]);

  useEffect(() => {
    lastSearch.current = searchParams.toString();
    if (navigationType !== "POP" || !navigationChanged) return;
    setChangeType(normalizeType(searchParams.get("itemType")));
    setQuery(searchParams.get("itemQ") || "");
    setDebouncedQuery(searchParams.get("itemQ") || "");
    const restoredCursor = searchParams.get("itemCursor");
    setCursor(restoredCursor);
    setCursorHistory(restoredCursor ? [null] : []);
  }, [navigationType, searchParams]);

  useEffect(() => { const timer = window.setTimeout(() => setDebouncedQuery(query.trim()), 300); return () => window.clearTimeout(timer); }, [query]);
  useEffect(() => {
    if (navigationType === "POP" && navigationChanged) return;
    const next = new URLSearchParams(searchParams);
    changeType ? next.set("itemType", changeType) : next.delete("itemType");
    debouncedQuery ? next.set("itemQ", debouncedQuery) : next.delete("itemQ");
    cursor ? next.set("itemCursor", cursor) : next.delete("itemCursor");
    if (next.toString() !== searchParams.toString()) setSearchParams(next, { replace: true });
  }, [changeType, cursor, debouncedQuery, setSearchParams]);

  useEffect(() => {
    if (resourceInvalid) { result.reset(null); return; }
    const params = new URLSearchParams({ limit: String(PAGE_LIMIT) });
    if (changeType) params.set("change_type", changeType);
    if (debouncedQuery) params.set("q", debouncedQuery);
    if (cursor) params.set("cursor", cursor);
    if (resourceChange) params.set("resource_change_id", resourceChange);
    void result.run(async (signal) => ({ key: requestKey, page: await apiFetch(`/projects/${encodeURIComponent(projectId)}/comparisons/${encodeURIComponent(comparisonId)}/item-changes?${params}`, { signal }) as ItemChangePage }));
    return result.cancel;
  }, [requestKey, resourceInvalid, reload]);

  function resetPage() {
    setCursor(null);
    setCursorHistory([]);
    setSearchParams((current) => { const next = new URLSearchParams(current); next.delete("itemChange"); next.delete("itemCursor"); return next; }, { replace: true });
  }

  const pendingSearch = query.trim() !== debouncedQuery;
  const confirmed = !pendingSearch && result.state.status === "ready" && result.data?.key === requestKey;
  const page = confirmed ? result.data?.page : null;
  const rows = page?.items || [];
  const interpretation = page?.interpretation;
  const authoritative = page?.algorithm_current === true && page?.comparison_state === "complete";
  const loading = !resourceInvalid && (pendingSearch || result.state.status === "loading" || result.state.status === "refreshing" || result.state.status === "idle");

  return <>
    {confirmed && !authoritative ? <StatusBanner tone="warning" title="Item history authority is unavailable"><p>{page?.algorithm_warning || "The comparison algorithm or completion state is not current. Recorded rows cannot establish authoritative change or absence conclusions."}</p></StatusBanner> : null}
    {confirmed ? <StatusBanner tone={authoritative && interpretation?.exact ? "success" : interpretation?.state === "not_computed" ? "warning" : "info"} title={authoritative && interpretation?.exact ? "Item history is exact for the published scope" : "Item history has interpretation limits"}>
      <p>{interpretation?.state === "not_computed" ? "Item-level history was not materialized. Empty results do not establish zero item changes." : "Inspect each row’s recorded fields, matching basis, and limitations before drawing conclusions about absence or permission changes."}</p>
      {interpretation?.limitations?.length ? <ul className="mt-1 list-disc pl-5">{interpretation.limitations.map((limitation) => <li key={limitation}>{limitation}</li>)}</ul> : null}
    </StatusBanner> : null}

    <section aria-label="Item change filters" className="comparison-filter-bar comparison-item-filter-bar"><div className="comparison-query-filters">
      <label>Search item history<input onChange={(event) => { setQuery(event.target.value); resetPage(); }} placeholder="Path, name, or provider item ID" type="search" value={query} /></label>
      <label>Change type<select onChange={(event) => { setChangeType(normalizeType(event.target.value)); resetPage(); }} value={changeType}><option value="">All item changes</option>{ITEM_CHANGE_TYPES.map((value) => <option key={value} value={value}>{humanizeEvidenceValue(value)}</option>)}</select></label>
      {(changeType || query) ? <button className="inventory-button-secondary" onClick={() => { setChangeType(""); setQuery(""); resetPage(); }} type="button">Clear item filters</button> : null}
    </div></section>
    {resourceChange ? <StatusBanner title={resourceInvalid ? "Invalid resource change reference" : "Items scoped to one resource change"}><p>{resourceInvalid ? "A valid numeric resource change identifier is required before loading rows." : `Showing materialized items for resource change ${resourceChange}.`}</p><button className="inventory-button-secondary mt-2" onClick={() => { setSearchParams((current) => { const next = new URLSearchParams(current); next.delete("resourceChange"); next.delete("itemCursor"); next.delete("itemChange"); return next; }, { replace: true }); }} type="button">Show all resource changes</button></StatusBanner> : null}

    <section aria-busy={loading} aria-labelledby="item-changes-title" className="comparison-results">
      <header><div><h2 id="item-changes-title">Item change history</h2><p>Materialized evidence snapshots. Changes in recorded metadata or fingerprints do not independently establish effective access changes.</p></div><span>Page {cursorHistory.length + 1} · up to {PAGE_LIMIT} rows</span></header>
      {result.state.error ? <StatusBanner tone="error" title="Item changes unavailable"><p>{result.state.error} No current item-level conclusion is shown.</p><button className="inventory-button-secondary mt-2" onClick={() => setReload((value) => value + 1)} type="button">Retry item changes</button></StatusBanner> : null}
      {loading ? <p className="p-4" role="status">Loading item changes…</p> : null}
      {confirmed && selectedId && !rows.some((row) => String(row.id) === selectedId) ? <StatusBanner title="Linked item is not on this result page"><p>Keep the original cursor and filters to reopen an item, or select one of the rows shown here.</p></StatusBanner> : null}
      {confirmed && rows.length === 0 ? <StatePanel description={changeType || debouncedQuery || resourceChange ? "No item changes match these server-side filters." : interpretation?.state === "not_computed" ? "Item history was not materialized; this does not mean zero change." : "No item changes were published within this comparison scope."} title="No item changes in view" /> : null}
      {confirmed && rows.length > 0 ? <div className="comparison-table-scroll"><table className="comparison-table comparison-item-table"><caption className="sr-only">Materialized item changes between the baseline and current run</caption><thead><tr><th>Change</th><th>Baseline</th><th>Current</th><th>Evidence</th><th>Match</th><th>Details</th></tr></thead><tbody>{rows.map((row) => {
        const selected = String(row.id) === selectedId;
        return <Fragment key={row.id}><tr><td><span className={`comparison-change-type is-${row.change_type === "indeterminate" ? "warning" : "neutral"}`}>{humanizeEvidenceValue(row.change_type)}</span><ProviderBadge provider={row.provider || "unknown"} /></td><td><strong className="comparison-item-path" title={itemPath(row.before)}>{itemPath(row.before)}</strong></td><td><strong className="comparison-item-path" title={itemPath(row.after)}>{itemPath(row.after)}</strong></td><td><span className={`evidence-state is-${row.evidence_state}`}>{humanizeEvidenceValue(row.evidence_state)}</span>{row.limitations?.length ? <small>{row.limitations.length} recorded limitations</small> : null}</td><td><strong>{humanizeEvidenceValue(row.match?.quality)}</strong><small>{humanizeEvidenceValue(row.match?.basis)}</small></td><td><button aria-controls={`item-change-${row.id}`} aria-expanded={selected} className="comparison-inspect-button" onClick={() => setSearchParams((current) => { const next = new URLSearchParams(current); selected ? next.delete("itemChange") : next.set("itemChange", String(row.id)); return next; }, { replace: true })} type="button">{selected ? "Close details" : "Inspect change"}<span className="sr-only"> {itemPath(row.after || row.before)}</span></button></td></tr>
        {selected ? <tr><td colSpan={6}><section className="space-y-4 p-3" id={`item-change-${row.id}`} aria-label={`Item change ${row.id} details`}>
          <div><h3 className="font-semibold">Why this change was recorded</h3><p>{(row.change_categories || []).map(humanizeEvidenceValue).join(" · ") || "Typed categories were not recorded."}</p><p className="text-sm">Match: {humanizeEvidenceValue(row.match?.basis)} · {humanizeEvidenceValue(row.match?.quality)}. Evidence: {humanizeEvidenceValue(row.evidence_state)}.</p></div>
          {row.limitations?.length ? <StatusBanner tone="warning" title="Item evidence limitations"><ul className="list-disc pl-5">{row.limitations.map((limitation) => <li key={limitation}>{limitation}</li>)}</ul></StatusBanner> : null}
          <SnapshotFieldDiff before={row.before} after={row.after} fields={ITEM_DIFF_FIELDS} title="Item recorded field differences" />
          <div className="flex flex-wrap gap-2">{([{ label: "Baseline", runId: baselineRunId, snapshot: row.before }, { label: "Current", runId: currentRunId, snapshot: row.after }]).map(({ label, runId, snapshot }) => {
            const scopedRun = typeof snapshot?.run_id === "string" ? snapshot.run_id : runId;
            const inventoryLink = itemInventoryLink(projectId, scopedRun, snapshot);
            return scopedRun ? <Fragment key={label}><Link className="inventory-button-secondary" to={`/projects/${encodeURIComponent(projectId)}/runs/${encodeURIComponent(scopedRun)}`}>{label} run evidence</Link>{inventoryLink ? <Link className="inventory-button-secondary" to={inventoryLink}>{label} item in scoped inventory</Link> : <span className="text-xs text-slate-500">{label}: exact item inventory reference unavailable.</span>}</Fragment> : <span key={label}>{label} run evidence unavailable.</span>;
          })}</div>
        </section></td></tr> : null}</Fragment>;
      })}</tbody></table></div> : null}
      <footer className="inventory-pagination"><span>Stable server order; all result pages remain available.</span><nav aria-label="Item change pages" className="inventory-page-controls"><button disabled={cursorHistory.length === 0 || loading} onClick={() => { const previous = cursorHistory.at(-1) ?? null; setCursorHistory((values) => values.slice(0, -1)); setCursor(previous); }} type="button">Previous</button><span aria-current="page">Page {cursorHistory.length + 1}</span><button disabled={!confirmed || !page?.next_cursor || loading} onClick={() => { setCursorHistory((values) => [...values, cursor]); setCursor(page?.next_cursor || null); }} type="button">Next</button></nav></footer>
    </section>
  </>;
}
