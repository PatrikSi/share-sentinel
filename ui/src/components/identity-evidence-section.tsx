import { useEffect, useId, useState } from "react";
import {
  IdentityEdgesView,
  IdentityExplanationView,
  IdentityLimitations,
  IdentityNodeSummary,
  IdentityPathsView,
  IdentitySnapshotSummary,
} from "@/components/identity-evidence-presentation";
import { StatePanel } from "@/components/state-panel";
import { StatusBanner } from "@/components/status-banner";
import { humanizeEvidenceValue } from "@/lib/access-evidence";
import { useIdentityEvidence } from "@/lib/use-identity-evidence";
import type { IdentityNode, identityReadFailure } from "@/lib/identity-evidence";

export type IdentityEvidenceProps = {
  projectId: string;
  runId: string;
  resourceId: number;
  onAccessDenied: () => void;
};
const labelClass = "flex min-w-0 flex-col gap-2 text-xs font-semibold";
const selectClass =
  "min-w-0 w-full max-w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-xs text-slate-900 dark:border-slate-600 dark:bg-slate-900 dark:text-slate-100";
function nodeLabel(node: IdentityNode) {
  return `${node.native_id} · ${node.identity_key}${node.display_name ? ` — ${node.display_name}` : ""}`;
}
function nodeOptions(items: IdentityNode[], selected: IdentityNode | null) {
  return selected && !items.some((node) => node.identity_key === selected.identity_key)
    ? [selected, ...items]
    : items;
}
function Loading({ children }: { children: string }) {
  return (
    <p className="text-xs" role="status">
      {children}
    </p>
  );
}
function Failure({
  value,
  reload,
}: {
  value?: ReturnType<typeof identityReadFailure>;
  reload: () => void;
}) {
  return value ? (
    <StatusBanner title={value.title} tone={value.tone}>
      <p>{value.message}</p>
      {value.reload ? (
        <button className="inventory-button-secondary mt-2" onClick={reload} type="button">
          Reload identity snapshots
        </button>
      ) : null}
    </StatusBanner>
  ) : null;
}
function Pager({
  label,
  cursor,
  history,
  next,
  busy,
  onPage,
}: {
  label: string;
  cursor: string | null;
  history: Array<string | null>;
  next: string | null;
  busy: boolean;
  onPage: (cursor: string | null, history: Array<string | null>) => unknown;
}) {
  const repeated = !!next && (next === cursor || history.includes(next));
  return (
    <div className="mt-3 space-y-2">
      <div aria-label={`${label} pagination`} className="flex flex-wrap items-center gap-2" role="group">
        <button
          aria-label={`Previous ${label} page`}
          className="inventory-button-secondary"
          disabled={busy || !history.length}
          onClick={() => void onPage(history.at(-1) || null, history.slice(0, -1))}
          type="button"
        >
          Previous
        </button>
        <span className="text-xs">Page {history.length + 1}</span>
        <button
          aria-label={`Next ${label} page`}
          className="inventory-button-secondary"
          disabled={busy || !next || repeated || history.length >= 100}
          onClick={() => next && void onPage(next, [...history, cursor])}
          type="button"
        >
          Next
        </button>
      </div>
      {repeated || (next && history.length >= 100) ? (
        <p className="text-xs" role="status">
          Continuation repeated or reached the bounded page limit. Reload snapshots before continuing; no
          completeness is inferred.
        </p>
      ) : null}
    </div>
  );
}

export function IdentityEvidenceSection(props: IdentityEvidenceProps) {
  const state = useIdentityEvidence(props),
    id = useId();
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!state.snapshot) return;
    // Local expiry presentation only. This timer performs no evidence/API read.
    const remaining = Date.parse(state.snapshot.expires_at) - Date.now();
    if (remaining <= 0) return;
    const timer = window.setTimeout(
      () => setNow(Date.now()),
      Math.max(100, Math.min(60_000, remaining + 1)),
    );
    return () => window.clearTimeout(timer);
  }, [state.snapshot, now]);
  const snapshot = state.snapshot,
    subjectOptions = nodeOptions(state.subjects?.items || [], state.subject),
    groupOptions = nodeOptions(state.groups?.items || [], state.group);
  const unscopedFailure = !state.snapshots
    ? Object.values(state.failures).find((value) => value?.reload)
    : null;
  const reload = () => {
    void state.reload();
  };
  if (!state.admitted)
    return (
      <StatePanel
        title="Identity evidence scope unavailable"
        description="No identity detail is being shown. Confirm current sign-in and project access, then reload access evidence."
        tone="warning"
      />
    );
  return (
    <div className="min-w-0 space-y-4">
      <StatusBanner title="Historical identity observations" tone="info">
        <p>
          Stable provider/issuer identities are primary; names are display labels. Uploaded snapshots do
          not prove provider origin or current membership. Effective access remains unknown.
        </p>
      </StatusBanner>
      <button
        className="inventory-button-secondary"
        disabled={state.loading.snapshots}
        onClick={reload}
        type="button"
      >
        Reload identity snapshots
      </button>
      {state.loading.snapshots ? <Loading>Loading stored identity snapshots…</Loading> : null}
      <Failure reload={reload} value={unscopedFailure || state.failures.snapshots} />
      {state.snapshots ? (
        <>
          <p className="text-xs">
            {state.snapshots.items.length} snapshots on this page. Run identity coverage:{" "}
            {humanizeEvidenceValue(state.snapshots.coverage_state)}. Coverage describes retained source
            observations, not the whole directory or current authorization.
          </p>
          {state.snapshots.items.length ? (
            <div className={labelClass}>
              <label htmlFor={`${id}-snapshot`}>{"Identity snapshot (stable ID)"}</label>
              <select
                className={selectClass}
                id={`${id}-snapshot`}
                onChange={(event) =>
                  state.chooseSnapshot(
                    state.snapshots!.items.find((value) => value.id === event.target.value) || null,
                  )
                }
                value={snapshot?.id || ""}
              >
                <option value="">Choose a stored snapshot</option>
                {state.snapshots.items.map((value) => (
                  <option key={value.id} value={value.id}>
                    {value.id} · {value.provider} · {value.freshness} · {value.state}
                  </option>
                ))}
              </select>
            </div>
          ) : (
            <StatePanel
              title="No identity snapshot returned"
              description="This run did not return a snapshot on this page. It does not establish missing membership, denied access or complete directory coverage."
            />
          )}
          <Pager
            busy={state.loading.snapshots}
            cursor={state.pages.snapshots.cursor}
            history={state.pages.snapshots.history}
            label="snapshots"
            next={state.snapshots.next_cursor}
            onPage={state.loadSnapshots}
          />
          {state.snapshots.truncated ? (
            <p className="text-xs">
              Additional snapshots are not shown on this page.
              {!state.snapshots.next_cursor ? " The API did not provide a continuation." : ""}
            </p>
          ) : null}
          <IdentityLimitations items={state.snapshots.limitations} />
        </>
      ) : null}
      {snapshot ? (
        <>
          <IdentitySnapshotSummary now={Math.max(now, Date.now())} snapshot={snapshot} />
          {!snapshot.supported ? (
            <StatePanel
              title="Snapshot contract is unsupported"
              description="Metadata is shown for provenance, but this version cannot interpret its identity details. Choose a supported snapshot; no membership or access decision is inferred."
              tone="warning"
            />
          ) : !snapshot.digest ? (
            <StatePanel
              title="Snapshot finalization is unconfirmed"
              description="No consumer digest is finalized. Reload snapshots before choosing a subject; no successful empty result is inferred."
              tone="warning"
            />
          ) : (
            <>
              <section aria-labelledby={`${id}-subject-title`} className="min-w-0 space-y-3">
                <h4 className="text-sm font-semibold" id={`${id}-subject-title`}>
                  Choose a stored subject
                </h4>
                <div className={labelClass}>
                  <label htmlFor={`${id}-kind`}>{"Identity kind"}</label>
                  <select
                    className={selectClass}
                    disabled={state.loading.subjects}
                    id={`${id}-kind`}
                    onChange={(event) => state.changeKind(event.target.value)}
                    value={state.subjectKind}
                  >
                    {["all", "user", "group", "device", "application", "unknown"].map((kind) => (
                      <option key={kind} value={kind}>
                        {humanizeEvidenceValue(kind)}
                      </option>
                    ))}
                  </select>
                </div>
                {state.loading.subjects ? <Loading>Loading bounded stored identities…</Loading> : null}
                <Failure reload={reload} value={state.failures.subjects} />
                {state.subjects ? (
                  <>
                    <div className={labelClass}>
                      <label htmlFor={`${id}-subject`}>{"Subject identity (stable IDs first)"}</label>
                      <select
                        className={selectClass}
                        disabled={state.loading.subjects}
                        id={`${id}-subject`}
                        onChange={(event) =>
                          state.chooseSubject(
                            subjectOptions.find((value) => value.identity_key === event.target.value) ||
                              null,
                          )
                        }
                        value={state.subject?.identity_key || ""}
                      >
                        <option value="">Choose a stored identity</option>
                        {subjectOptions.map((value) => (
                          <option key={value.identity_key} value={value.identity_key}>
                            {nodeLabel(value)}
                          </option>
                        ))}
                      </select>
                    </div>
                    {!state.subjects.items.length ? (
                      <p className="text-xs">
                        No identity was returned for this kind and page. This is not a directory absence
                        conclusion.
                      </p>
                    ) : null}
                    <Pager
                      busy={state.loading.subjects}
                      cursor={state.pages.subjects.cursor}
                      history={state.pages.subjects.history}
                      label="subjects"
                      next={state.subjects.next_cursor}
                      onPage={state.loadSubjects}
                    />
                    {state.subjects.truncated ? (
                      <p className="text-xs">
                        Only this bounded identity page is shown; additional stored identities remain.
                      </p>
                    ) : null}
                  </>
                ) : state.failures.subjects && !state.failures.subjects.reload ? (
                  <button
                    className="inventory-button-secondary"
                    onClick={() =>
                      void state.loadSubjects(state.pages.subjects.cursor, state.pages.subjects.history)
                    }
                    type="button"
                  >
                    Retry subject page
                  </button>
                ) : null}
                {state.subject ? (
                  <IdentityNodeSummary label="Selected subject" node={state.subject} />
                ) : null}
              </section>
              <section aria-labelledby={`${id}-explain-title`} className="min-w-0 space-y-3">
                <h4 className="text-sm font-semibold" id={`${id}-explain-title`}>
                  Match stored permissions for this resource
                </h4>
                <p className="text-xs">
                  This explicit audited read matches exact identities and bounded recorded paths. It does
                  not contact the provider or calculate current allow/deny.
                </p>
                <button
                  className="inventory-button-primary"
                  disabled={!state.subject || state.loading.explanation}
                  onClick={() => void state.explain()}
                  type="button"
                >
                  Explain selected subject
                </button>
                {state.loading.explanation ? (
                  <Loading>Matching retained identity and permission evidence…</Loading>
                ) : null}
                <Failure reload={reload} value={state.failures.explanation} />
                {state.explanation ? <IdentityExplanationView value={state.explanation} /> : null}
              </section>
              <section aria-labelledby={`${id}-paths-title`} className="min-w-0 space-y-3">
                <h4 className="text-sm font-semibold" id={`${id}-paths-title`}>
                  Inspect a recorded membership path
                </h4>
                <p className="text-xs">
                  Choose an exact stored group. A missing path does not prove current nonmembership, and
                  a positive path does not grant access.
                </p>
                <button
                  className="inventory-button-secondary"
                  disabled={state.loading.groups}
                  onClick={() => void state.loadGroups()}
                  type="button"
                >
                  Load stored groups
                </button>
                {state.loading.groups ? <Loading>Loading stored group identities…</Loading> : null}
                <Failure reload={reload} value={state.failures.groups} />
                {state.groups ? (
                  <>
                    <div className={labelClass}>
                      <label htmlFor={`${id}-group`}>{"Group identity (stable IDs first)"}</label>
                      <select
                        className={selectClass}
                        disabled={state.loading.groups}
                        id={`${id}-group`}
                        onChange={(event) =>
                          state.chooseGroup(
                            groupOptions.find((value) => value.identity_key === event.target.value) ||
                              null,
                          )
                        }
                        value={state.group?.identity_key || ""}
                      >
                        <option value="">Choose a stored group</option>
                        {groupOptions.map((value) => (
                          <option key={value.identity_key} value={value.identity_key}>
                            {nodeLabel(value)}
                          </option>
                        ))}
                      </select>
                    </div>
                    {!state.groups.items.length ? (
                      <p className="text-xs">
                        No group was returned on this page; no nonmembership conclusion is supported.
                      </p>
                    ) : null}
                    <Pager
                      busy={state.loading.groups}
                      cursor={state.pages.groups.cursor}
                      history={state.pages.groups.history}
                      label="groups"
                      next={state.groups.next_cursor}
                      onPage={state.loadGroups}
                    />
                  </>
                ) : null}
                {state.group ? <IdentityNodeSummary label="Selected group" node={state.group} /> : null}
                <button
                  className="inventory-button-secondary"
                  disabled={!state.subject || !state.group || state.loading.paths}
                  onClick={() => void state.inspectPaths()}
                  type="button"
                >
                  Inspect selected group's paths
                </button>
                {state.loading.paths ? <Loading>Inspecting bounded historical paths…</Loading> : null}
                <Failure reload={reload} value={state.failures.paths} />
                {state.paths ? (
                  <>
                    <StatusBanner
                      title={
                        state.paths.state === "observed_path"
                          ? "Historical membership path observed"
                          : state.paths.state === "not_observed"
                            ? "No path observed within the reported selected-group scope"
                            : "Membership remains unknown"
                      }
                      tone={
                        state.paths.state === "unknown" || state.paths.truncated ? "warning" : "info"
                      }
                    >
                      <p>
                        Effective decision remains unknown. Observed paths are historical; reported
                        absence is never current nonmembership or denied access.
                      </p>
                      <p>
                        Visited edges: {state.paths.visited_edges}; analysis states:{" "}
                        {state.paths.analysis_states}.
                        {state.paths.truncated ? " Analysis was bounded or truncated." : ""}
                      </p>
                    </StatusBanner>
                    <IdentityPathsView paths={state.paths.paths} />
                    <IdentityLimitations items={state.paths.limitations} />
                  </>
                ) : null}
              </section>
              <section aria-labelledby={`${id}-edges-title`} className="min-w-0 space-y-3">
                <h4 className="text-sm font-semibold" id={`${id}-edges-title`}>
                  Inspect stored direct edges
                </h4>
                <p className="text-xs">
                  Direct membership or local token records are separate from transitive path analysis and
                  from current access.
                </p>
                <div className={labelClass}>
                  <label htmlFor={`${id}-edges-filter`}>{"Direct edge filter"}</label>
                  <select
                    className={selectClass}
                    disabled={state.loading.edges}
                    id={`${id}-edges-filter`}
                    onChange={(event) =>
                      state.changeEdgeFilter(event.target.value as "all" | "subject" | "group")
                    }
                    value={state.edgeFilter}
                  >
                    <option value="all">All direct edges in this snapshot</option>
                    <option value="subject">Member equals selected subject</option>
                    <option value="group">Parent equals selected group</option>
                  </select>
                </div>
                <button
                  className="inventory-button-secondary"
                  disabled={
                    state.loading.edges ||
                    (state.edgeFilter === "subject" && !state.subject) ||
                    (state.edgeFilter === "group" && !state.group)
                  }
                  onClick={() => void state.loadEdges()}
                  type="button"
                >
                  Load stored direct edges
                </button>
                {state.loading.edges ? <Loading>Loading a bounded direct-edge page…</Loading> : null}
                <Failure reload={reload} value={state.failures.edges} />
                {state.edges ? (
                  <>
                    <IdentityEdgesView value={state.edges} />
                    <Pager
                      busy={state.loading.edges}
                      cursor={state.pages.edges.cursor}
                      history={state.pages.edges.history}
                      label="edges"
                      next={state.edges.next_cursor}
                      onPage={state.loadEdges}
                    />
                    {state.edges.truncated ? (
                      <p className="text-xs">Additional direct edges remain beyond this page.</p>
                    ) : null}
                  </>
                ) : null}
              </section>
            </>
          )}
        </>
      ) : null}
    </div>
  );
}
