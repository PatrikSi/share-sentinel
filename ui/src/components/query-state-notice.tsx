import { LatestQueryState } from "@/lib/use-latest-query";

function formatConfirmedAt(value: string | null): string {
  if (!value) return "an unknown time";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString();
}

export function QueryStateNotice({
  label,
  state,
  onRetry,
  showRefreshing = true,
}: {
  label: string;
  state: LatestQueryState;
  onRetry: () => void;
  showRefreshing?: boolean;
}) {
  if (state.status === "refreshing" && showRefreshing) {
    return (
      <div className="mt-4 rounded-md border border-sky-200 bg-sky-50 p-3 text-sm text-sky-800 dark:border-sky-900/50 dark:bg-sky-950/30 dark:text-sky-200" role="status">
        Refreshing {label}. Last-confirmed data remain visible until the latest request finishes.
      </div>
    );
  }

  if (state.status !== "stale" && state.status !== "unavailable") return null;

  const hasConfirmedData = state.status === "stale" && !!state.lastConfirmedAt;
  return (
    <div
      className={`mt-4 flex flex-wrap items-center justify-between gap-3 rounded-md border p-3 text-sm ${
        hasConfirmedData
          ? "border-amber-300 bg-amber-50 text-amber-900 dark:border-amber-900/50 dark:bg-amber-950/30 dark:text-amber-200"
          : "border-rose-300 bg-rose-50 text-rose-800 dark:border-rose-900/50 dark:bg-rose-950/30 dark:text-rose-200"
      }`}
      role="alert"
    >
      <span>
        {hasConfirmedData
          ? `The latest ${label} request failed. Showing data last confirmed ${formatConfirmedAt(state.lastConfirmedAt)}; they may reflect the previous selection, filter, or page.`
          : `${label} are unavailable because no request has completed successfully.`}{" "}
        {state.error || "Retry when the service is available."}
      </span>
      <button aria-label={`Retry ${label}`} className="rounded-md border border-current px-3 py-2 text-xs font-semibold" onClick={onRetry} type="button">
        Retry
      </button>
    </div>
  );
}
