import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { apiFetch } from "@/lib/api";
import { inventoryListingPath, inventoryScopeKey, type InventoryListingScope } from "@/lib/inventory-view-query";
import type { InventoryEndpoint, InventoryItem, InventoryResource } from "@/lib/inventory-view";

type Rows = InventoryItem[] | InventoryResource[] | InventoryEndpoint[];
type Navigation = { scope: string; cursor: string | null; history: Array<string | null> };
type Response = { items: Rows; nextCursor: string | null };
type Result = Response & { request: string; loading: boolean; error: string | null };
type Denial = { boundary: string; refresh: number; error: string };
export type InventoryListingLoader = (path: string, init: { signal: AbortSignal }) => Promise<unknown>;
const MAX_CURSOR_LENGTH = 8192;
const MAX_CURSOR_PAGES = 100;
const EMPTY: Response = { items: [], nextCursor: null };

function responsePage(value: unknown): Response {
  if (!value || typeof value !== "object") throw new Error("The inventory response was unavailable.");
  const page = value as { items?: unknown; next_cursor?: unknown };
  if (!Array.isArray(page.items) || page.items.length > 200
    || (page.next_cursor != null && (typeof page.next_cursor !== "string" || page.next_cursor.length > MAX_CURSOR_LENGTH))) {
    throw new Error("The inventory response did not contain a valid bounded page.");
  }
  return { items: page.items as Rows, nextCursor: typeof page.next_cursor === "string" && page.next_cursor ? page.next_cursor : null };
}

export function inventoryRequestDenied(error: unknown): boolean {
  // apiFetch emits a structured403 and, after its refresh boundary, the fixed
  // Unauthorized error for401. No response payload is interpreted as a grant.
  const status = error && typeof error === "object" && "status" in error ? error.status : null;
  return status === 401 || status === 403 || (error instanceof Error && error.message === "Unauthorized");
}

/** One active page, no cross-scope result or authority cache. */
export function useInventoryListing({
  scope, enabled = true, refreshNonce, onPageChange, loader = apiFetch,
}: {
  scope: InventoryListingScope;
  enabled?: boolean;
  refreshNonce: number;
  onPageChange?: () => void;
  loader?: InventoryListingLoader;
}) {
  const scopeKey = inventoryScopeKey(scope);
  const boundary = JSON.stringify([scope.projectId, scope.generation]);
  const epoch = useRef({ key: "", value: 0 });
  const activation = JSON.stringify([scopeKey, enabled]);
  if (epoch.current.key !== activation) epoch.current = { key: activation, value: epoch.current.value + 1 };
  const navigationScope = JSON.stringify([scopeKey, epoch.current.value]);
  const [navigation, setNavigation] = useState<Navigation>({ scope: navigationScope, cursor: null, history: [] });
  // Derive reset navigation before rendering/fetching a changed filter or
  // admission boundary; no prior cursor survives a disabled/re-enabled scope.
  const currentNavigation = navigation.scope === navigationScope ? navigation : { scope: navigationScope, cursor: null, history: [] };
  const request = JSON.stringify([epoch.current.value, scopeKey, currentNavigation.cursor, refreshNonce]);
  const currentRequest = useRef(request);
  currentRequest.current = request;
  const sequence = useRef(0);
  const mounted = useRef(true);
  const pageChanged = useRef(onPageChange);
  pageChanged.current = onPageChange;
  const [result, setResult] = useState<Result>({ ...EMPTY, request: "", loading: false, error: null });
  const [confirmed, setConfirmed] = useState<{ scope: string; epoch: number; time: Date } | null>(null);
  const [denial, setDenial] = useState<Denial | null>(null);
  const blocked = denial?.boundary === boundary && denial.refresh === refreshNonce;
  const canLoad = enabled && !!scope.projectId && !blocked;
  const visible = canLoad && result.request === request ? result : null;
  const loading = canLoad && (!visible || visible.loading);
  const items = scope.tab === "items" ? (visible?.items || []) as InventoryItem[] : [];
  const resources = scope.tab === "resources" ? (visible?.items || []) as InventoryResource[] : [];
  const endpoints = scope.tab === "endpoints" ? (visible?.items || []) as InventoryEndpoint[] : [];

  const admission = useRef({ boundary, navigationScope, refreshNonce, enabled, blocked });
  admission.current = { boundary, navigationScope, refreshNonce, enabled, blocked };
  // Project-level refusals may come from parallel metadata/facet reads. Bind
  // the action to project/generation, then use the latest query admission;
  // never clear a newer project or reuse a captured refresh/cursor namespace.
  const withdraw = useCallback((message: string) => {
    const current = admission.current;
    if (!mounted.current || current.boundary !== boundary) return;
    current.blocked = true;
    sequence.current += 1;
    setConfirmed(null);
    setNavigation({ scope: current.navigationScope, cursor: null, history: [] });
    setResult({ ...EMPTY, request: "", loading: false, error: message });
    setDenial({ boundary, refresh: current.refreshNonce, error: message });
  }, [boundary]);

  const isAdmitted = useCallback(() => mounted.current && admission.current.boundary === boundary
    && admission.current.enabled && !admission.current.blocked, [boundary]);

  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; sequence.current += 1; };
  }, []);

  useEffect(() => {
    setNavigation((previous) => previous.scope === navigationScope ? previous : { scope: navigationScope, cursor: null, history: [] });
    pageChanged.current?.();
  }, [navigationScope]);

  useEffect(() => {
    if (!canLoad) return;
    const controller = new AbortController();
    const id = ++sequence.current;
    const active = () => mounted.current && !controller.signal.aborted && sequence.current === id && currentRequest.current === request;
    // A changed request already derives empty/loading synchronously. Avoid a
    // second commit before its response; a loader-only revalidation still
    // clears the matching request's previously confirmed rows.
    setResult((previous) => previous.request === request
      ? { ...EMPTY, request, loading: true, error: null }
      : previous);
    Promise.resolve().then(() => active() ? loader(inventoryListingPath(scope, currentNavigation.cursor), { signal: controller.signal }) : null)
      .then((payload) => {
        if (!active()) return;
        const page = responsePage(payload);
        setResult({ ...page, request, loading: false, error: null });
        setConfirmed({ scope: scopeKey, epoch: epoch.current.value, time: new Date() });
        setDenial(null);
      })
      .catch((error: unknown) => {
        if (!active()) return;
        const message = error instanceof Error ? error.message : "Inventory request failed.";
        setResult({ ...EMPTY, request, loading: false, error: message });
        if (inventoryRequestDenied(error)) withdraw(message);
      });
    return () => { controller.abort(); sequence.current += 1; };
  }, [request, canLoad, loader]);

  const rawNext = visible?.nextCursor || null;
  const paginationNotice = rawNext && (rawNext === currentNavigation.cursor || currentNavigation.history.includes(rawNext))
    ? "The server repeated a pagination cursor. Return to the first page to request a fresh view."
    : rawNext && currentNavigation.history.length >= MAX_CURSOR_PAGES - 1
      ? "This view retains at most 100 pages. Return to the first page or narrow the filters to continue; further records may exist."
      : null;
  const nextCursor = paginationNotice ? null : rawNext;
  const actionSequence = sequence.current;
  const moveNext = useCallback(() => {
    if (!mounted.current || currentRequest.current !== request || sequence.current !== actionSequence || !canLoad) return;
    if (!nextCursor || visible?.loading) return;
    pageChanged.current?.();
    setNavigation({ scope: navigationScope, cursor: nextCursor, history: [...currentNavigation.history, currentNavigation.cursor] });
  }, [navigationScope, visible, nextCursor, currentNavigation, request, actionSequence, canLoad]);
  const movePrev = useCallback(() => {
    if (!mounted.current || currentRequest.current !== request || sequence.current !== actionSequence || !canLoad) return;
    if (!currentNavigation.history.length || loading) return;
    pageChanged.current?.();
    setNavigation({ scope: navigationScope, cursor: currentNavigation.history.at(-1) ?? null, history: currentNavigation.history.slice(0, -1) });
  }, [navigationScope, currentNavigation, loading, request, actionSequence, canLoad]);
  const moveToPage = useCallback((page: number) => {
    if (!mounted.current || currentRequest.current !== request || sequence.current !== actionSequence || !canLoad) return;
    const currentPage = currentNavigation.history.length + 1;
    if (!Number.isInteger(page) || page < 1 || page === currentPage || loading) return;
    if (page === currentPage + 1) { moveNext(); return; }
    if (page > currentPage) return;
    pageChanged.current?.();
    setNavigation({ scope: navigationScope, cursor: currentNavigation.history[page - 1] ?? null, history: currentNavigation.history.slice(0, page - 1) });
  }, [navigationScope, currentNavigation, loading, moveNext, request, actionSequence, canLoad]);

  return {
    items, resources, endpoints,
    cursor: currentNavigation.cursor,
    cursorHistory: currentNavigation.history,
    nextCursor, paginationNotice,
    loading,
    error: blocked ? denial?.error || null : visible?.error || null,
    lastLoadedAt: canLoad && confirmed?.scope === scopeKey && confirmed.epoch === epoch.current.value ? confirmed.time : null,
    denied: blocked,
    moveNext, movePrev, moveToPage, withdraw, isAdmitted,
  };
}
