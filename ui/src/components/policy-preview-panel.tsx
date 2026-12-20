import { StatusBanner } from "@/components/status-banner";
import {
  POLICY_PREVIEW_LIMITATIONS,
  type PolicyPreview,
  type PreviewSubject,
  type PolicySubjectOption,
} from "@/lib/policy-configuration";

export function PolicyPreviewPanel({
  kind,
  subjectId,
  options,
  optionError,
  optionsLoading,
  loading,
  error,
  disabled,
  result,
  onKind,
  onSubject,
  onLoadOptions,
  onPreview,
}: {
  kind: PreviewSubject["kind"];
  subjectId: string;
  options: PolicySubjectOption[] | null;
  optionError: string | null;
  optionsLoading: boolean;
  loading: boolean;
  error: string | null;
  disabled: boolean;
  result: PolicyPreview | null;
  onKind: (kind: PreviewSubject["kind"]) => void;
  onSubject: (id: string) => void;
  onLoadOptions: () => void;
  onPreview: () => void;
}) {
  return (
    <section aria-labelledby="policy-preview-title" className="workspace-card min-w-0 space-y-4">
      <h2 className="text-lg font-semibold" id="policy-preview-title">
        Preview retained evidence
      </h2>
      <p className="text-sm">
        Apply this draft to one complete retained run or comparison. Preview creates no findings and
        performs no collection. At most 200 retained rows and five examples per policy are examined or
        shown.
      </p>
      <StatusBanner title="Incomplete evidence coverage" tone="warning">
        {POLICY_PREVIEW_LIMITATIONS}
      </StatusBanner>
      <div className="grid gap-3 md:grid-cols-2">
        <label className="text-sm">
          Snapshot kind
          <select
            className="mt-1 block w-full rounded-md border p-2 dark:bg-slate-900"
            disabled={disabled || loading}
            onChange={(event) => onKind(event.target.value as PreviewSubject["kind"])}
            value={kind}
          >
            <option value="run">Complete run</option>
            <option value="comparison">Complete comparison</option>
          </select>
        </label>
        <label className="text-sm">
          Preview subject ID
          <input
            autoComplete="off"
            className="mt-1 block w-full rounded-md border p-2 font-mono text-sm dark:bg-slate-900"
            disabled={disabled || loading}
            onChange={(event) => onSubject(event.target.value)}
            spellCheck={false}
            value={subjectId}
          />
        </label>
      </div>
      <div className="flex flex-wrap gap-2">
        <button
          className="inventory-toolbar-button"
          disabled={disabled || optionsLoading || loading}
          onClick={onLoadOptions}
          type="button"
        >
          {optionsLoading ? "Loading complete snapshots…" : "Load recent complete snapshots"}
        </button>
        <button
          className="inventory-button-primary"
          disabled={disabled || loading || !subjectId.trim()}
          onClick={onPreview}
          type="button"
        >
          {loading ? "Previewing retained evidence…" : "Preview policy draft"}
        </button>
      </div>
      {optionError ? <StatusBanner tone="error">{optionError}</StatusBanner> : null}
      {options ? (
        <label className="block text-sm">
          Recent complete {kind === "run" ? "runs" : "comparisons"}
          <select
            className="mt-1 block w-full rounded-md border p-2 dark:bg-slate-900"
            disabled={disabled || loading}
            onChange={(event) => onSubject(event.target.value)}
            value={options.some((row) => row.id === subjectId) ? subjectId : ""}
          >
            <option value="">Choose a retained snapshot</option>
            {options.map((row) => (
              <option key={row.id} value={row.id}>
                {row.label} · {row.id}
              </option>
            ))}
          </select>
          <span className="mt-1 block text-xs text-muted">
            At most the 50 newest complete snapshots. For an older retained snapshot, enter its ID. An
            empty list does not prove that no older snapshots exist.
          </span>
        </label>
      ) : null}
      {error ? (
        <StatusBanner title="Preview unavailable" tone="error">
          {error}
        </StatusBanner>
      ) : null}
      {result ? (
        <div className="space-y-3">
          <p className="break-all text-sm">
            Preview of {result.subject.kind} <code>{result.subject.id}</code> · base revision{" "}
            {result.base_revision} · proposed configuration <code>{result.configuration_hash}</code>.
          </p>
          <p className="text-sm">
            Examined {result.coverage.examined} rows; omitted at least {result.coverage.omitted_at_least}
            ; oversized rows with unknown interpretation: {result.coverage.oversized_rows}.{" "}
            {result.coverage.truncated
              ? "The retained-row limit truncated this preview."
              : "The row limit was not reached; collection coverage is still incomplete."}
          </p>
          <ul className="list-disc space-y-1 pl-5 text-sm">
            {result.coverage.limitations.map((limitation) => (
              <li key={limitation}>{limitation}</li>
            ))}
          </ul>
          <div
            aria-label="Policy preview counts"
            className="max-w-full overflow-x-auto"
            role="region"
            tabIndex={0}
          >
            <table className="data-table min-w-[640px]">
              <caption className="sr-only">Counts from examined retained evidence only</caption>
              <thead>
                <tr>
                  {["Policy", "Matched", "Suppressed", "Unknown", "Example evidence IDs"].map(
                    (heading) => (
                      <th className="whitespace-nowrap" key={heading} scope="col">
                        {heading}
                      </th>
                    ),
                  )}
                </tr>
              </thead>
              <tbody>
                {result.policies.map((policy) => (
                  <tr key={policy.id}>
                    <th className="break-words text-left font-normal" scope="row">
                      {policy.id}
                    </th>
                    <td>{policy.matched}</td>
                    <td>{policy.suppressed}</td>
                    <td>{policy.unknown}</td>
                    <td>
                      {policy.samples.length
                        ? policy.samples
                            .map((sample) => `${sample.evidence_id} (${sample.result})`)
                            .join(", ")
                        : "None in examined rows"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : null}
    </section>
  );
}
