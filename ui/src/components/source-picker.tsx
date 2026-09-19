import { useEffect, useId, useState } from "react";

import { apiFetch } from "@/lib/api";

type SourceOption = { id: string; display_name: string; provider?: string };
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function sourceOption(value: unknown): SourceOption | null {
  if (!value || typeof value !== "object") return null;
  const row = value as Record<string, unknown>;
  if (typeof row.id !== "string" || !UUID_PATTERN.test(row.id) || typeof row.display_name !== "string") return null;
  return { id: row.id, display_name: row.display_name, provider: typeof row.provider === "string" ? row.provider : undefined };
}

/** A bounded server search, with the current selection retained across searches. */
export function SourcePicker({ projectId, value, onChange }: {
  projectId: string;
  value: string;
  onChange: (value: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [options, setOptions] = useState<SourceOption[]>([]);
  const [selected, setSelected] = useState<SourceOption | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [more, setMore] = useState(false);
  const [reload, setReload] = useState(0);
  const feedbackId = useId();

  useEffect(() => {
    const timer = window.setTimeout(() => setDebouncedQuery(query.trim()), 250);
    return () => window.clearTimeout(timer);
  }, [query]);

  useEffect(() => {
    const controller = new AbortController();
    const params = new URLSearchParams({ limit: "50" });
    if (debouncedQuery) params.set("q", debouncedQuery);
    setLoading(true);
    setError(null);
    setOptions([]);
    setMore(false);
    apiFetch(`/projects/${encodeURIComponent(projectId)}/sources?${params}`, { signal: controller.signal })
      .then((data) => {
        if (controller.signal.aborted) return;
        if (!Array.isArray(data?.items)) throw new Error("Source search returned an invalid response.");
        setOptions(data.items.slice(0, 50).map(sourceOption).filter((row: SourceOption | null): row is SourceOption => row !== null));
        setMore(typeof data.next_cursor === "string" && !!data.next_cursor);
      })
      .catch((caught) => {
        if (!controller.signal.aborted) setError(caught instanceof Error ? caught.message : "Sources could not be loaded.");
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [debouncedQuery, projectId, reload]);

  useEffect(() => {
    const controller = new AbortController();
    setSelected(null);
    if (UUID_PATTERN.test(value)) {
      apiFetch(`/projects/${encodeURIComponent(projectId)}/sources/${encodeURIComponent(value)}`, { signal: controller.signal })
        .then((data) => { if (!controller.signal.aborted) setSelected(sourceOption(data)); })
        .catch(() => { /* Keep the explicit filter even if its display name is unavailable. */ });
    }
    return () => controller.abort();
  }, [projectId, value]);

  const busy = loading || query.trim() !== debouncedQuery;
  const hasSelection = !busy && options.some((row) => row.id === value);
  return (
    <div className="grid gap-2 sm:grid-cols-2">
      <label>Find source<input aria-describedby={feedbackId} maxLength={512} onChange={(event) => setQuery(event.target.value)} placeholder="Name, provider, or assessed identity" type="search" value={query} /></label>
      <label>Source<select aria-busy={busy} aria-describedby={feedbackId} onChange={(event) => onChange(event.target.value)} value={value}>
        <option value="">All sources</option>
        {value && !hasSelection ? <option value={value}>{selected?.id === value ? selected.display_name : `Selected source (${value})`}</option> : null}
        {!busy ? options.map((row) => <option key={row.id} value={row.id}>{row.display_name}{row.provider ? ` · ${row.provider}` : ""}</option>) : null}
      </select></label>
      <div aria-live="polite" className="text-xs text-slate-500 sm:col-span-2" id={feedbackId}>
        {error ? <span role="alert">{error} <button className="underline" onClick={() => setReload((current) => current + 1)} type="button">Retry source search</button></span>
          : busy ? "Loading sources…"
            : more ? "Showing the first 50 matches. Refine the search to find another source."
              : options.length === 0 ? "No sources match this search. The current comparison filter is unchanged." : `${options.length.toLocaleString()} matching sources`}
      </div>
    </div>
  );
}
