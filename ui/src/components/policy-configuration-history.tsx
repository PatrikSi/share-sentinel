import { StatusBanner } from "@/components/status-banner";
import { type PolicyHistory } from "@/lib/policy-configuration";

export function PolicyConfigurationHistory({
  history,
  currentRevision,
  loading,
  error,
  disabled,
  page,
  previous,
  onPrevious,
  onNext,
  onReload,
  onRollback,
}: {
  history: PolicyHistory | null;
  currentRevision: number;
  loading: boolean;
  error: string | null;
  disabled: boolean;
  page: number;
  previous: boolean;
  onPrevious: () => void;
  onNext: () => void;
  onReload: () => void;
  onRollback: (revision: number) => void;
}) {
  return (
    <section aria-labelledby="policy-history-title" className="workspace-card min-w-0 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-lg font-semibold" id="policy-history-title">
          Configuration history
        </h2>
        <button className="inventory-toolbar-button" disabled={loading} onClick={onReload} type="button">
          Reload configuration history
        </button>
      </div>
      <p className="text-sm text-muted">
        At most 50 immutable revisions per page, newest first. Rolling back publishes a new revision;
        existing finding occurrences are never rewritten. Revision 0 is the built-in default
        configuration.
      </p>
      {error ? (
        <StatusBanner title="Configuration history unavailable" tone="error">
          {error}
        </StatusBanner>
      ) : null}
      {loading ? <p role="status">Loading configuration history…</p> : null}
      {history?.items.length ? (
        <ol className="space-y-3">
          {history.items.map((entry) => (
            <li className="min-w-0 rounded-md border p-3 text-sm" key={entry.revision}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="font-semibold">
                  Revision {entry.revision}
                  {entry.revision === currentRevision ? " · current" : ""}
                </h3>
                {entry.revision < currentRevision ? (
                  <button
                    className="inventory-toolbar-button"
                    disabled={disabled || loading}
                    onClick={() => onRollback(entry.revision)}
                    type="button"
                  >
                    Review rollback to revision {entry.revision}
                  </button>
                ) : null}
              </div>
              <p className="text-muted">
                {entry.updated_at ? new Date(entry.updated_at).toLocaleString() : "No time recorded"} ·{" "}
                {entry.actor_user_id ? `User ${entry.actor_user_id}` : "Actor removed or unavailable"}
                {entry.rollback_revision !== null
                  ? ` · rolled back from revision ${entry.rollback_revision}`
                  : ""}
              </p>
              {entry.note ? (
                <p className="mt-2 whitespace-pre-wrap [overflow-wrap:anywhere]">{entry.note}</p>
              ) : null}
              <details className="mt-2">
                <summary>Configuration and effective policies for revision {entry.revision}</summary>
                <p className="mt-2 break-all">
                  Configuration hash: <code>{entry.configuration_hash}</code> · catalogue{" "}
                  {entry.catalogue_version}: <code>{entry.catalogue_hash}</code>
                </p>
                <ul className="mt-2 space-y-1">
                  {entry.policies.map((policy) => (
                    <li key={policy.id}>
                      <code>{policy.id}</code>: {policy.enabled ? "enabled" : "disabled"},{" "}
                      {policy.severity}
                      {policy.id === "smb.write_observed"
                        ? `, minimum observed capabilities ${policy.thresholds.minimum_allowed_capabilities}`
                        : ""}
                    </li>
                  ))}
                </ul>
              </details>
            </li>
          ))}
        </ol>
      ) : history && !loading && !error ? (
        <p className="text-sm">
          No published revisions are available on this page. Built-in defaults at revision 0 remain
          distinct from a published revision.
        </p>
      ) : null}
      <nav
        aria-label="Policy configuration history pagination"
        className="flex flex-wrap items-center justify-between gap-2"
      >
        <button
          className="inventory-toolbar-button"
          disabled={!previous || loading}
          onClick={onPrevious}
          type="button"
        >
          Previous revisions page
        </button>
        <span className="text-sm">Page {page}</span>
        <button
          className="inventory-toolbar-button"
          disabled={!history?.next_cursor || loading || !!error}
          onClick={onNext}
          type="button"
        >
          Older revisions
        </button>
      </nav>
    </section>
  );
}
