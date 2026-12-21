import { StatePanel } from "@/components/state-panel";
import { StatusBanner } from "@/components/status-banner";
import { CONNECTION_OBSERVATION_DESCRIPTION, diagnosticCategory } from "@/lib/run-diagnostics";
import { CursorPager } from "./cursor-pager";
import { issueSeverityLabel, issueSeverityTone } from "./presentation";
import type { RunIssue, RunIssueSeverity } from "./types";
import type { RunDiagnosticsController } from "./use-run-diagnostics";

export function RunDiagnosticsPanel({
  diagnostics,
  sharePointRun,
  runStatus,
  onSearch,
  onFocusEndpoint,
  onCompare,
  onRetry,
}: {
  diagnostics: RunDiagnosticsController;
  sharePointRun: boolean;
  runStatus?: string;
  onSearch: (issue: RunIssue) => void;
  onFocusEndpoint: (issue: RunIssue) => void;
  onCompare: () => void;
  onRetry: () => void;
}) {
  const {
    issuesBusy,
    issueCategory,
    changeDiagnosticCategory,
    issueCount,
    connectionCount,
    issueSearch,
    setIssueSearch,
    issueSeverity,
    setIssueSeverity,
    issuePage,
    firstIssue,
    issueNotice,
    canNextIssue,
    canPreviousIssue,
    nextIssue,
    previousIssue,
    issuesError,
    issues,
    diagnosticCount,
    selectedIssueId,
    setSelectedIssueId,
    selectedIssue,
  } = diagnostics;
  return (
    <div
      aria-labelledby="run-tab-issues"
      className="workspace-section grid gap-4 xl:grid-cols-[360px_minmax(0,1fr)]"
      id="run-panel-issues"
      role="tabpanel"
      tabIndex={0}
    >
      <div aria-busy={issuesBusy} className="workspace-card">
        <div>
          <h2 className="text-lg font-semibold">Run Diagnostics</h2>
          <p className="mt-1 text-sm text-slate-600 dark:text-slate-300">
            Collection issues are shown first. Choose a category to inspect its recorded messages,
            sources, resources, and paths.
          </p>
        </div>

        <div className="mt-4 grid gap-3">
          <label className="text-sm font-medium text-slate-700 dark:text-slate-300">
            Diagnostic category
            <select
              aria-label="Diagnostic category"
              className="mt-2 w-full rounded-2xl border border-slate-300 bg-white px-3 py-3 text-sm dark:border-slate-700 dark:bg-slate-900"
              onChange={(event) => changeDiagnosticCategory(diagnosticCategory(event.target.value))}
              value={issueCategory}
            >
              <option value="issue">Collection issues ({issueCount.toLocaleString()})</option>
              <option value="connection_observation">
                Connection observations ({connectionCount.toLocaleString()})
              </option>
              <option value="all">
                All diagnostics ({(issueCount + connectionCount).toLocaleString()})
              </option>
            </select>
          </label>
          {issueCategory !== "issue" ? (
            <p className="text-xs text-slate-600 dark:text-slate-300">
              {CONNECTION_OBSERVATION_DESCRIPTION}
            </p>
          ) : null}
          <label className="text-sm font-medium text-slate-700 dark:text-slate-300">
            Search diagnostic text
            <input
              className="mt-2 w-full rounded-2xl border border-slate-300 bg-white px-3 py-3 text-sm dark:border-slate-700 dark:bg-slate-900"
              placeholder="Code, message, source, resource, or path"
              value={issueSearch}
              onChange={(event) => setIssueSearch(event.target.value)}
            />
          </label>
          {issueCategory !== "connection_observation" ? (
            <label className="text-sm font-medium text-slate-700 dark:text-slate-300">
              Recorded severity
              <select
                aria-label="Recorded severity"
                className="mt-2 w-full rounded-2xl border border-slate-300 bg-white px-3 py-3 text-sm dark:border-slate-700 dark:bg-slate-900"
                value={issueSeverity}
                onChange={(event) => setIssueSeverity(event.target.value as RunIssueSeverity)}
              >
                <option value="all">All severities</option>
                <option value="error">Errors only</option>
                <option value="warn">Warnings only</option>
              </select>
            </label>
          ) : null}
        </div>

        <div className="mt-4">
          <CursorPager
            busy={issuesBusy}
            canNext={canNextIssue}
            canPrevious={canPreviousIssue}
            label="Run diagnostics"
            onNext={nextIssue}
            onPrevious={previousIssue}
            page={issuePage}
            onFirst={firstIssue}
            notice={issueNotice}
          />
        </div>

        {issuesError ? (
          <div className="mt-4">
            <StatusBanner tone="error" title="Run Diagnostics Unavailable">
              <p>{issuesError}</p>
              <button
                className="mt-2 rounded-md border border-current px-3 py-2 text-xs font-semibold"
                onClick={onRetry}
                type="button"
              >
                Retry diagnostics
              </button>
            </StatusBanner>
          </div>
        ) : null}

        {issuesBusy ? (
          <p className="mt-4 text-sm text-muted" role="status">
            Updating diagnostics…
          </p>
        ) : null}
        {!issuesBusy && !issuesError && issues.length === 0 ? (
          <div className="mt-4">
            <StatePanel
              title={
                issueCategory === "issue"
                  ? "No Collection Issues In View"
                  : issueCategory === "connection_observation"
                    ? "No Connection Observations In View"
                    : "No Diagnostics In View"
              }
              description={
                diagnosticCount > 0
                  ? "No records match the current filters. Clear the search or severity filter to broaden the view."
                  : runStatus === "INGESTING"
                    ? "The worker is still ingesting. No records in this category have been recorded yet."
                    : "No records in this category were recorded for this run."
              }
            />
          </div>
        ) : null}

        <ul className="mt-4 max-h-[560px] space-y-2 overflow-auto">
          {issues.map((issue) => (
            <li key={issue.id}>
              <button
                className={`w-full rounded-2xl border px-4 py-3 text-left transition ${
                  selectedIssueId === issue.id
                    ? "border-emerald-600 bg-emerald-50 dark:bg-emerald-900/20"
                    : "border-slate-300 bg-white hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-950/40 dark:hover:bg-slate-900/80"
                }`}
                onClick={() => setSelectedIssueId(issue.id)}
                type="button"
              >
                <div className="flex flex-wrap items-center gap-2">
                  <span
                    className={`rounded-full border px-2 py-1 text-[10px] font-semibold uppercase tracking-[0.16em] ${issueSeverityTone(issue)}`}
                  >
                    {issueSeverityLabel(issue)}
                  </span>
                  <span className="text-xs font-semibold uppercase tracking-[0.16em] text-muted">
                    {issue.code}
                  </span>
                </div>
                <p className="mt-2 text-sm font-semibold">{issue.message}</p>
                <div className="mt-2 space-y-1 text-xs text-muted">
                  {issue.endpoint_key ? (
                    <p>
                      {sharePointRun ? "Site" : "Host"}: {issue.endpoint_key}
                    </p>
                  ) : null}
                  {issue.resource_name ? (
                    <p>
                      {sharePointRun ? "Library" : "Resource"}: {issue.resource_name}
                    </p>
                  ) : null}
                  {issue.path ? <p className="break-all font-mono">{issue.path}</p> : null}
                </div>
              </button>
            </li>
          ))}
        </ul>
      </div>

      <div className="workspace-card">
        {selectedIssue ? (
          <div className="space-y-5">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">
                  {selectedIssue.category === "connection_observation"
                    ? "Selected Connection Observation"
                    : "Selected Collection Issue"}
                </p>
                <h2 className="mt-2 text-2xl font-semibold tracking-tight">{selectedIssue.code}</h2>
              </div>
              <span
                className={`rounded-full border px-3 py-1 text-[11px] font-semibold uppercase tracking-[0.16em] ${issueSeverityTone(selectedIssue)}`}
              >
                {issueSeverityLabel(selectedIssue)}
              </span>
            </div>

            {selectedIssue.category === "connection_observation" ? (
              <p className="text-sm text-slate-600 dark:text-slate-300">
                {CONNECTION_OBSERVATION_DESCRIPTION} Original recorded severity: {selectedIssue.severity}
                .
              </p>
            ) : null}

            <div className="rounded-2xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-slate-900/80">
              <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">
                Message
              </p>
              <p className="mt-2 text-sm text-slate-700 dark:text-slate-200">{selectedIssue.message}</p>
            </div>

            <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-4">
              <div className="rounded-2xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-slate-900/80">
                <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">
                  {sharePointRun ? "Site" : "Host"}
                </p>
                <p className="mt-1 break-all text-sm font-semibold">
                  {selectedIssue.endpoint_key || "Unavailable"}
                </p>
              </div>
              <div className="rounded-2xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-slate-900/80">
                <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">
                  {sharePointRun ? "Library" : "Resource"}
                </p>
                <p className="mt-1 text-sm font-semibold">
                  {selectedIssue.resource_name || "Unavailable"}
                </p>
              </div>
              <div className="rounded-2xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-slate-900/80">
                <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">
                  Recorded
                </p>
                <p className="mt-1 text-sm font-semibold">
                  {new Date(selectedIssue.created_at).toLocaleString()}
                </p>
              </div>
              <div className="rounded-2xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-slate-900/80">
                <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">
                  Diagnostic ID
                </p>
                <p className="mt-1 text-sm font-semibold">{selectedIssue.id}</p>
              </div>
            </div>

            <div className="rounded-2xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-slate-900/80">
              <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">
                Path
              </p>
              <p className="mt-2 break-all font-mono text-xs text-slate-600 dark:text-slate-300">
                {selectedIssue.path || "No path recorded"}
              </p>
            </div>

            <div className="flex flex-wrap gap-2">
              {selectedIssue.endpoint_key ? (
                <button
                  className="rounded-2xl bg-slate-900 px-4 py-2 text-xs font-semibold uppercase tracking-[0.16em] text-white transition hover:bg-slate-800 dark:bg-slate-100 dark:text-slate-900 dark:hover:bg-white"
                  onClick={() => onFocusEndpoint(selectedIssue)}
                  type="button"
                >
                  Focus {sharePointRun ? "Site" : "Host"}
                </button>
              ) : null}
              <button
                className="rounded-2xl border border-slate-300 px-4 py-2 text-xs font-semibold uppercase tracking-[0.16em] transition hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
                onClick={() => onSearch(selectedIssue)}
                type="button"
              >
                Search Related Items
              </button>
              <button
                className="rounded-2xl border border-slate-300 px-4 py-2 text-xs font-semibold uppercase tracking-[0.16em] transition hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
                onClick={onCompare}
                type="button"
              >
                Compare With Baseline
              </button>
            </div>
          </div>
        ) : (
          <StatePanel
            title="Select A Diagnostic Record"
            description={
              diagnosticCount > 0
                ? `Choose a record from the list to inspect the message and pivot into ${sharePointRun ? "site" : "host"} or item review.`
                : "No diagnostic records in this category are currently available for this run."
            }
          />
        )}
      </div>
    </div>
  );
}
