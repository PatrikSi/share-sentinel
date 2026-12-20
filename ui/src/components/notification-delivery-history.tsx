import {
  DELIVERY_STATES,
  notificationTime,
  type DeliveryPage,
  type DeliveryState,
  type NotificationDelivery,
} from "@/lib/notifications";

export function NotificationDeliveryHistory({
  page,
  filter,
  loading,
  error,
  disabled,
  canPrevious,
  pageNumber,
  onFilter,
  onPrevious,
  onNext,
  onReload,
  onRedrive,
}: {
  page: DeliveryPage | null;
  filter: DeliveryState | "";
  loading: boolean;
  error: string | null;
  disabled: boolean;
  canPrevious: boolean;
  pageNumber: number;
  onFilter: (state: DeliveryState | "") => void;
  onPrevious: () => void;
  onNext: () => void;
  onReload: () => void;
  onRedrive: (delivery: NotificationDelivery) => void;
}) {
  return (
    <section
      aria-busy={loading}
      aria-labelledby="notification-history-title"
      className="workspace-card space-y-3 min-w-0"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold" id="notification-history-title">
            Delivery history
          </h2>
          <p className="text-sm text-muted">
            Newest first, at most 50 records per page. Delivery is at least once; retries can duplicate
            an external notification.
          </p>
        </div>
        <label className="text-sm">
          Delivery state
          <select
            className="ml-2 rounded-md border p-2 dark:bg-slate-900"
            disabled={loading}
            onChange={(event) => onFilter(event.target.value as DeliveryState | "")}
            value={filter}
          >
            <option value="">All states</option>
            {DELIVERY_STATES.map((state) => (
              <option key={state} value={state}>
                {state}
              </option>
            ))}
          </select>
        </label>
      </div>
      {loading ? (
        <p className="text-sm text-muted" role="status">
          Refreshing delivery history…
        </p>
      ) : null}
      {error ? (
        <div className="space-y-2" role="alert">
          <p className="text-sm text-rose-700 dark:text-rose-300">{error}</p>
          <button className="inventory-toolbar-button" onClick={onReload} type="button">
            Reload delivery history from first page
          </button>
        </div>
      ) : null}
      {page?.items.length ? (
        <div
          aria-label="Delivery history table"
          className="max-w-full overflow-x-auto"
          role="region"
          tabIndex={0}
        >
          <table className="data-table min-w-[760px] [overflow-wrap:normal]">
            <caption className="sr-only">Notification attempts and delivery recovery</caption>
            <thead>
              <tr>
                {[
                  "Destination / event",
                  "State",
                  "Attempts",
                  "Timing",
                  "Safe diagnostic",
                  "Recovery",
                ].map((text) => (
                  <th className="whitespace-nowrap" key={text} scope="col">
                    {text}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {page.items.map((row) => (
                <tr key={row.id}>
                  <td>
                    <p className="font-semibold">{row.destination_label}</p>
                    <p className="text-xs">{row.kind}</p>
                    <code className="break-all text-xs">{row.id}</code>
                  </td>
                  <td className="whitespace-nowrap">{row.state}</td>
                  <td>
                    {row.attempts} attempts
                    <br />
                    {row.redrives} / 2 redrives
                  </td>
                  <td className="text-xs">
                    Created {notificationTime(row.created_at)}
                    <br />
                    {row.finished_at
                      ? `Finished ${notificationTime(row.finished_at)}`
                      : `Next attempt ${notificationTime(row.next_attempt_at)}`}
                  </td>
                  <td className="break-words text-xs">{row.last_error_code || "No error recorded"}</td>
                  <td>
                    {row.state === "dead" && row.redrives < 2 ? (
                      <button
                        className="inventory-toolbar-button"
                        disabled={disabled}
                        onClick={() => onRedrive(row)}
                        type="button"
                      >
                        Review redrive
                      </button>
                    ) : (
                      <span className="text-xs text-muted">
                        {row.state === "dead" ? "Redrive budget exhausted" : "No manual action"}
                      </span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : page && !loading && !error ? (
        <p className="text-sm text-muted">
          No delivery history in this view. This does not confirm that notification delivery is
          configured or healthy.
        </p>
      ) : !page && !loading && !error ? (
        <p className="text-sm text-muted">Delivery history needs a fresh read.</p>
      ) : null}
      <nav
        aria-label="Notification delivery history pagination"
        className="flex flex-wrap items-center justify-between gap-2"
      >
        <button
          className="inventory-toolbar-button"
          disabled={!canPrevious || loading || !!error}
          onClick={onPrevious}
          type="button"
        >
          Previous
        </button>
        <span className="text-sm">Page {pageNumber}</span>
        <button
          className="inventory-toolbar-button"
          disabled={!page?.next_cursor || loading || !!error}
          onClick={onNext}
          type="button"
        >
          Next
        </button>
      </nav>
    </section>
  );
}
