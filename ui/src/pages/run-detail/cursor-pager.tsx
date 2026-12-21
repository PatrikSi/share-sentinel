type CursorPagerProps = {
  label: string;
  page: number;
  canPrevious: boolean;
  canNext: boolean;
  busy: boolean;
  onPrevious: () => void;
  onNext: () => void;
  onFirst?: () => void;
  notice?: string | null;
};

export function CursorPager({
  label,
  page,
  canPrevious,
  canNext,
  busy,
  onPrevious,
  onNext,
  onFirst,
  notice,
}: CursorPagerProps) {
  return (
    <div>
      <nav aria-label={`${label} pagination`} className="mb-3 flex flex-wrap items-center gap-2">
        <span aria-live="polite" className="mr-auto text-xs text-muted">
          Page {page}
        </span>
        {onFirst && page > 1 ? (
          <button
            className="rounded-md border border-slate-300 px-3 py-2 text-xs font-semibold disabled:opacity-50 dark:border-slate-700"
            disabled={busy}
            onClick={onFirst}
            type="button"
          >
            First page
          </button>
        ) : null}
        <button
          className="rounded-md border border-slate-300 px-3 py-2 text-xs font-semibold disabled:opacity-50 dark:border-slate-700"
          disabled={!canPrevious || busy}
          onClick={onPrevious}
          type="button"
        >
          Previous
        </button>
        <button
          className="rounded-md border border-slate-300 px-3 py-2 text-xs font-semibold disabled:opacity-50 dark:border-slate-700"
          disabled={!canNext || busy}
          onClick={onNext}
          type="button"
        >
          Next
        </button>
      </nav>
      {notice ? (
        <p className="mb-3 text-xs text-slate-600 dark:text-slate-300" role="status">
          {notice}
        </p>
      ) : null}
    </div>
  );
}
