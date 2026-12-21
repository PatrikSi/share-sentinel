import { StatusBanner } from "@/components/status-banner";
import { CursorPager } from "./cursor-pager";
import { ItemResultCard } from "./item-result-card";
import { MAX_SAVED_QUERIES } from "./search-presets";
import type { RunBrowserController } from "./use-run-browser";

export function RunSearchPanel({
  browser,
  onRetry,
}: {
  browser: RunBrowserController;
  onRetry: () => void;
}) {
  const {
    globalItemsBusy,
    globalQuery,
    setGlobalQuery,
    globalProvider,
    setGlobalProvider,
    globalExposure,
    setGlobalExposure,
    globalIncludeDeleted,
    setGlobalIncludeDeleted,
    globalExt,
    setGlobalExt,
    savedQueryError,
    setSavedQueryError,
    savedQueryLabel,
    setSavedQueryLabel,
    saveCurrentQuery,
    savedQueries,
    removeSavedQuery,
    applySavedQuery,
    globalPage,
    firstGlobal,
    globalNotice,
    canNextGlobal,
    canPreviousGlobal,
    nextGlobal,
    previousGlobal,
    globalItemsError,
    globalItems,
  } = browser;
  return (
    <>
      {browser.accessError ? (
        <StatusBanner tone="error" title="Run access could not be confirmed">
          <p>{browser.accessError}</p>
          <p className="mt-1">
            Previously displayed inventory has been withdrawn. Retry to make a fresh access check.
          </p>
          <button
            className="mt-2 rounded-md border border-current px-3 py-2 text-xs font-semibold"
            onClick={onRetry}
            type="button"
          >
            Retry run access
          </button>
        </StatusBanner>
      ) : null}
      {!browser.accessError ? (
        <div
          aria-labelledby="run-tab-search"
          className="workspace-section space-y-4"
          id="run-panel-search"
          role="tabpanel"
          tabIndex={0}
        >
          <div aria-busy={globalItemsBusy} className="workspace-card">
            <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
              <div>
                <h2 className="text-lg font-semibold">Run-Scoped Search</h2>
                <p className="mt-1 text-sm text-slate-600 dark:text-slate-300">
                  Search items across the full run and keep browser-local query, source, exposure,
                  deletion, and extension filters for quick recall.
                </p>
              </div>
              <div className="flex flex-wrap items-end gap-2">
                <div>
                  <input
                    aria-label="Search items across this run"
                    className="rounded-2xl border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-900"
                    placeholder="Query"
                    value={globalQuery}
                    onChange={(event) => setGlobalQuery(event.target.value)}
                  />
                </div>
                <label className="text-[10px] font-semibold uppercase tracking-wide text-muted">
                  Source
                  <select
                    aria-label="Source"
                    className="mt-1 rounded-2xl border border-slate-300 bg-white px-3 py-2 text-xs normal-case tracking-normal text-slate-800 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100"
                    onChange={(event) => setGlobalProvider(event.target.value)}
                    value={globalProvider}
                  >
                    <option value="">All</option>
                    <option value="sharepoint">SharePoint</option>
                    <option value="smb">SMB</option>
                    <option value="nfs">NFS</option>
                  </select>
                </label>
                <label className="text-[10px] font-semibold uppercase tracking-wide text-muted">
                  Exposure
                  <select
                    aria-label="Exposure"
                    className="mt-1 rounded-2xl border border-slate-300 bg-white px-3 py-2 text-xs normal-case tracking-normal text-slate-800 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100"
                    onChange={(event) => setGlobalExposure(event.target.value)}
                    value={globalExposure}
                  >
                    <option value="">Any</option>
                    <option value="ANONYMOUS">Anonymous</option>
                    <option value="EXTERNAL">External</option>
                    <option value="BROAD_INTERNAL">Broad internal</option>
                    <option value="USER_VISIBLE">User-visible (not public)</option>
                    <option value="RESTRICTED">Restricted</option>
                    <option value="UNKNOWN">Unknown</option>
                  </select>
                </label>
                <label className="flex items-center gap-2 rounded-2xl border border-slate-300 px-3 py-2 text-xs font-semibold text-slate-600 dark:border-slate-700 dark:text-slate-300">
                  <input
                    checked={globalIncludeDeleted}
                    className="accent-emerald-600"
                    onChange={(event) => setGlobalIncludeDeleted(event.target.checked)}
                    type="checkbox"
                  />
                  Include deleted
                </label>
                <div>
                  <input
                    aria-label="Filter run search by file extension"
                    className="w-24 rounded-2xl border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-900"
                    placeholder=".ext"
                    value={globalExt}
                    onChange={(event) => setGlobalExt(event.target.value)}
                  />
                </div>
                <div className="flex items-center gap-2">
                  <input
                    aria-describedby={savedQueryError ? "saved-query-error" : undefined}
                    aria-label="Name this browser-local search preset"
                    className="w-36 rounded-2xl border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-900"
                    placeholder="Save local preset..."
                    value={savedQueryLabel}
                    onChange={(event) => {
                      setSavedQueryLabel(event.target.value);
                      setSavedQueryError(null);
                    }}
                  />
                  <button
                    className="rounded-2xl bg-slate-900 px-3 py-2 text-xs font-semibold uppercase tracking-[0.16em] text-white transition hover:bg-slate-800 dark:bg-slate-100 dark:text-slate-900 dark:hover:bg-white"
                    onClick={saveCurrentQuery}
                    type="button"
                  >
                    Save preset
                  </button>
                </div>
              </div>
            </div>

            {savedQueryError ? (
              <div className="mb-4">
                <StatusBanner tone="error" title="Preset not available">
                  <p id="saved-query-error">{savedQueryError}</p>
                </StatusBanner>
              </div>
            ) : null}

            {savedQueries.length > 0 ? (
              <div className="mb-4">
                <p className="mb-2 text-xs text-muted dark:text-slate-400">
                  Stored in this browser for this run only. Up to {MAX_SAVED_QUERIES} presets are
                  retained.
                </p>
                <div className="flex flex-wrap gap-2">
                  {savedQueries.map((saved) => (
                    <div
                      key={saved.id}
                      className="flex items-center gap-2 rounded-full bg-slate-100 px-3 py-1 text-xs dark:bg-slate-800"
                    >
                      <button
                        className="font-semibold"
                        onClick={() => applySavedQuery(saved)}
                        title={
                          [
                            saved.q,
                            saved.ext,
                            saved.provider,
                            saved.exposure,
                            saved.includeDeleted ? "include deleted" : "",
                          ]
                            .filter(Boolean)
                            .join(" · ") || "Saved run search"
                        }
                        type="button"
                      >
                        {saved.label}
                      </button>
                      <button
                        aria-label={`Remove saved preset ${saved.label}`}
                        className="text-muted"
                        onClick={() => removeSavedQuery(saved.id)}
                        type="button"
                      >
                        Remove
                      </button>
                    </div>
                  ))}
                </div>
              </div>
            ) : null}

            <CursorPager
              busy={globalItemsBusy}
              canNext={canNextGlobal}
              canPrevious={canPreviousGlobal}
              label="Run search"
              onNext={nextGlobal}
              onPrevious={previousGlobal}
              page={globalPage}
              onFirst={firstGlobal}
              notice={globalNotice}
            />

            {globalItemsError ? (
              <StatusBanner tone="error" title="Run search unavailable">
                <p>{globalItemsError}</p>
                <p className="mt-1">No search result is being shown. Retrying is safe.</p>
                <button
                  className="mt-2 rounded-md border border-current px-3 py-2 text-xs font-semibold"
                  onClick={onRetry}
                  type="button"
                >
                  Retry search
                </button>
              </StatusBanner>
            ) : null}
            {globalItemsBusy ? (
              <p className="text-sm text-muted" role="status">
                Updating run search…
              </p>
            ) : null}
            {!globalItemsBusy && !globalItemsError && globalItems.length === 0 ? (
              <p className="text-sm text-muted">
                No run-scoped search results match the current query.
              </p>
            ) : null}
            <ul className="max-h-[360px] space-y-2 overflow-auto">
              {globalItems.map((item) => (
                <ItemResultCard item={item} key={item.id} />
              ))}
            </ul>
          </div>
        </div>
      ) : null}
    </>
  );
}
