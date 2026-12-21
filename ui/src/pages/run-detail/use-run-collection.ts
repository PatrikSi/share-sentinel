import { useEffect, useRef, useState } from "react";

import { apiFetch } from "@/lib/api";

type Cursor = { scope: string; cursor: string | null; history: Array<string | null> };
const MAX_PAGES = 100;

/** A cursor belongs to the complete filter/parent scope, never just a route. */
export function useRunCursor(scope: string) {
  const [stored, setStored] = useState<Cursor>({ scope, cursor: null, history: [] });
  const current = stored.scope === scope ? stored : { scope, cursor: null, history: [] };
  useEffect(() => {
    setStored({ scope, cursor: null, history: [] });
  }, [scope]);
  return {
    ...current,
    next: (next: string | null) => {
      if (
        !next ||
        next === current.cursor ||
        current.history.includes(next) ||
        current.history.length >= MAX_PAGES - 1
      )
        return;
      setStored({ scope, cursor: next, history: [...current.history, current.cursor] });
    },
    previous: () => {
      if (!current.history.length) return;
      const history = [...current.history];
      setStored({ scope, cursor: history.pop() ?? null, history });
    },
    reset: () => setStored({ scope, cursor: null, history: [] }),
  };
}

export function runCursorNotice(
  next: string | null,
  cursor: ReturnType<typeof useRunCursor>,
): string | null {
  if (!next) return null;
  if (next === cursor.cursor || cursor.history.includes(next))
    return "The server repeated a pagination cursor. No further page was requested; return to the first page to refresh this view.";
  if (cursor.history.length >= MAX_PAGES - 1)
    return "This view retains at most 100 pages. Return to the first page or narrow the filters to continue; further records may exist.";
  return null;
}

type Page<T> = { items: T[]; next_cursor: string | null };
type Stored<T> = {
  key: string;
  page: Page<T>;
  status: "loading" | "ready" | "error";
  error: string | null;
};

export function privateReadDenied(error: unknown): boolean {
  return (
    !!error &&
    typeof error === "object" &&
    "status" in error &&
    [401, 403, 404].includes(Number(error.status))
  );
}

/** One mounted run collection, with one confirmed page and no shared cache. */
export function useRunCollection<T>({
  scope,
  path,
  enabled,
  visible = enabled,
  reloadNonce,
  maxRows,
  fallback,
  onDenied,
}: {
  scope: string;
  path: string;
  enabled: boolean;
  visible?: boolean;
  reloadNonce: number;
  maxRows: number;
  fallback: string;
  onDenied: (error: unknown) => void;
}) {
  const request = JSON.stringify([scope, path, reloadNonce, maxRows]);
  const visit = useRef({ request, sequence: 0 });
  if (visit.current.request !== request)
    visit.current = { request, sequence: visit.current.sequence + 1 };
  const key = JSON.stringify([request, visit.current.sequence]);
  const [stored, setStored] = useState<Stored<T> | null>(null);
  const confirmed = useRef<Stored<T> | null>(null);
  const admission = useRef({ key, enabled });
  admission.current = { key, enabled };
  const deniedCallback = useRef(onDenied);
  deniedCallback.current = onDenied;

  useEffect(() => {
    if (!enabled || (confirmed.current?.key === key && confirmed.current.status === "ready")) return;
    const controller = new AbortController();
    const current = () =>
      !controller.signal.aborted && admission.current.enabled && admission.current.key === key;
    setStored({ key, page: { items: [], next_cursor: null }, status: "loading", error: null });
    apiFetch(path, { signal: controller.signal })
      .then((data: unknown) => {
        if (!current()) return;
        if (!data || typeof data !== "object" || !("items" in data) || !Array.isArray(data.items)) {
          throw new Error(
            "The run collection response was not a page of records. Retry to request a fresh page.",
          );
        }
        if (data.items.length > maxRows)
          throw new Error(
            "The run collection exceeded the requested page bound. No partial records are shown; retry to request a fresh bounded page.",
          );
        const next = "next_cursor" in data ? data.next_cursor : null;
        if (next !== null && next !== undefined && (typeof next !== "string" || next.length > 8192)) {
          throw new Error(
            "The run collection returned an invalid pagination cursor. Retry to request a fresh page.",
          );
        }
        const result: Stored<T> = {
          key,
          page: { items: data.items as T[], next_cursor: next || null },
          status: "ready",
          error: null,
        };
        confirmed.current = result;
        setStored(result);
      })
      .catch((error: unknown) => {
        if (!current()) return;
        confirmed.current = null;
        if (privateReadDenied(error)) deniedCallback.current(error);
        setStored({
          key,
          page: { items: [], next_cursor: null },
          status: "error",
          error: error instanceof Error ? error.message : fallback,
        });
      });
    return () => controller.abort();
  }, [enabled, key, path, fallback, maxRows]);

  const current = stored?.key === key ? stored : null;
  return {
    key,
    rows: visible ? current?.page.items || [] : [],
    next: visible ? current?.page.next_cursor || null : null,
    busy: enabled && (!current || current.status === "loading"),
    error: enabled ? current?.error || null : null,
  };
}

/** Route/security changes hide the former values before passive cleanup runs. */
export function useRunScopedState<T>(scope: string, initial: T) {
  const [stored, setStored] = useState({ scope, value: initial });
  const value = stored.scope === scope ? stored.value : initial;
  useEffect(() => {
    setStored({ scope, value: initial });
  }, [scope]);
  const update = (change: Partial<T> | ((current: T) => T)) =>
    setStored((previous) => {
      const current = previous.scope === scope ? previous.value : initial;
      return {
        scope,
        value: typeof change === "function" ? change(current) : { ...current, ...change },
      };
    });
  return [value, update] as const;
}

export function useRunDebouncedValue<T>(value: T, delay: number, scope: string) {
  const [stored, setStored] = useState({ scope, value });
  useEffect(() => {
    const timer = window.setTimeout(() => setStored({ scope, value }), delay);
    return () => window.clearTimeout(timer);
  }, [value, delay, scope]);
  return stored.scope === scope ? stored.value : value;
}
