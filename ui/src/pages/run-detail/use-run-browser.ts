import { useEffect, useState } from "react";

import { useSession, useSessionGeneration } from "@/lib/auth";
import { MAX_SAVED_QUERIES, newSavedQueryId, parseSavedQueries } from "./search-presets";
import type { Endpoint, Item, Resource, RunIssue, SavedQuery } from "./types";
import {
  runCursorNotice,
  useRunCollection,
  useRunCursor,
  useRunDebouncedValue,
  useRunScopedState,
} from "./use-run-collection";

const EMPTY_FILTERS = {
  endpointSearch: "",
  itemSearch: "",
  pathPrefix: "",
  globalQuery: "",
  globalExt: "",
  globalProvider: "",
  globalExposure: "",
  globalIncludeDeleted: false,
};

export function useRunBrowser({
  projectId,
  runId,
  activeTab,
  reloadNonce,
  available,
  onAccessDenied,
}: {
  projectId?: string;
  runId?: string;
  activeTab: string;
  reloadNonce: number;
  available: boolean;
  onAccessDenied?: (error: unknown) => void;
}) {
  const session = useSession(),
    generation = useSessionGeneration();
  const sessionReady =
    session.status === "authenticated" &&
    session.user?.is_active === true &&
    session.user?.is_approved === true;
  const scope = JSON.stringify([session.status, session.user?.id, generation, projectId, runId]);
  const [filters, update] = useRunScopedState(scope, EMPTY_FILTERS);
  const [retryNonce, setRetryNonce] = useState(0);
  const readScope = JSON.stringify([scope, reloadNonce, retryNonce]);
  const [withdrawn, setWithdrawn] = useState<{ scope: string; error: string } | null>(null);
  const accessError = withdrawn?.scope === readScope ? withdrawn.error : null;
  const admitted = available && sessionReady && !!projectId && !!runId && !accessError;
  const deny = (error: unknown) => {
    setWithdrawn({
      scope: readScope,
      error:
        error instanceof Error ? error.message : "Current access to this run could not be confirmed.",
    });
    onAccessDenied?.(error);
  };
  const base = `/projects/${encodeURIComponent(projectId || "")}/runs/${encodeURIComponent(runId || "")}`;
  const endpointSearch = useRunDebouncedValue(filters.endpointSearch, 300, scope);
  const itemSearch = useRunDebouncedValue(filters.itemSearch, 300, scope);
  const pathPrefix = useRunDebouncedValue(filters.pathPrefix, 300, scope);
  const globalQuery = useRunDebouncedValue(filters.globalQuery, 300, scope);
  const globalExt = useRunDebouncedValue(filters.globalExt, 300, scope);
  const globalProvider = useRunDebouncedValue(filters.globalProvider, 150, scope);
  const globalExposure = useRunDebouncedValue(filters.globalExposure, 150, scope);
  const endpointSettled = endpointSearch === filters.endpointSearch;
  const itemsSettled = itemSearch === filters.itemSearch && pathPrefix === filters.pathPrefix;
  const globalSettled =
    globalQuery === filters.globalQuery &&
    globalExt === filters.globalExt &&
    globalProvider === filters.globalProvider &&
    globalExposure === filters.globalExposure;
  const endpointPager = useRunCursor(JSON.stringify([scope, filters.endpointSearch]));
  const endpointQuery = new URLSearchParams({ limit: "100", search: endpointSearch });
  if (endpointPager.cursor) endpointQuery.set("cursor", endpointPager.cursor);
  const endpoints = useRunCollection<Endpoint>({
    scope: readScope,
    maxRows: 100,
    path: `${base}/endpoints?${endpointQuery}`,
    enabled: admitted && activeTab === "explore" && endpointSettled,
    visible: admitted && endpointSettled,
    reloadNonce,
    fallback: "Site and endpoint inventory could not be loaded.",
    onDenied: deny,
  });
  const [endpointSelection, setEndpointSelection] = useState<{ key: string; id: number } | null>(null);
  const selectedEndpoint =
    endpoints.rows.some((row) => row.id === endpointSelection?.id) &&
    endpointSelection?.key === endpoints.key
      ? endpointSelection.id
      : endpoints.rows[0]?.id || null;

  const resourcePager = useRunCursor(JSON.stringify([scope, endpoints.key, selectedEndpoint]));
  const resourceQuery = new URLSearchParams({ limit: "200" });
  if (resourcePager.cursor) resourceQuery.set("cursor", resourcePager.cursor);
  const resources = useRunCollection<Resource>({
    scope: readScope,
    maxRows: 200,
    path: `${base}/endpoints/${selectedEndpoint}/resources?${resourceQuery}`,
    enabled: admitted && activeTab === "explore" && !!selectedEndpoint,
    visible: admitted && !!selectedEndpoint,
    reloadNonce,
    fallback: "Resource inventory could not be loaded.",
    onDenied: deny,
  });
  const [resourceSelection, setResourceSelection] = useState<{ key: string; id: number } | null>(null);
  const selectedResource =
    resources.rows.some((row) => row.id === resourceSelection?.id) &&
    resourceSelection?.key === resources.key
      ? resourceSelection.id
      : resources.rows[0]?.id || null;
  const itemPager = useRunCursor(
    JSON.stringify([scope, resources.key, selectedResource, filters.itemSearch, filters.pathPrefix]),
  );
  const itemQuery = new URLSearchParams({ limit: "200", search: itemSearch });
  if (pathPrefix.trim()) itemQuery.set("path_prefix", pathPrefix.trim());
  if (itemPager.cursor) itemQuery.set("cursor", itemPager.cursor);
  const items = useRunCollection<Item>({
    scope: readScope,
    maxRows: 200,
    path: `${base}/resources/${selectedResource}/items?${itemQuery}`,
    enabled: admitted && activeTab === "explore" && !!selectedResource && itemsSettled,
    visible: admitted && !!selectedResource && itemsSettled,
    reloadNonce,
    fallback: "Items could not be loaded for this resource.",
    onDenied: deny,
  });

  const globalPager = useRunCursor(
    JSON.stringify([
      scope,
      filters.globalQuery,
      filters.globalExt,
      filters.globalProvider,
      filters.globalExposure,
      filters.globalIncludeDeleted,
    ]),
  );
  const globalParams = new URLSearchParams({ limit: "200", q: globalQuery });
  if (globalExt) globalParams.set("ext", globalExt);
  if (globalProvider) globalParams.set("provider", globalProvider);
  if (globalExposure) globalParams.set("exposure", globalExposure);
  if (filters.globalIncludeDeleted) globalParams.set("include_deleted", "true");
  if (globalPager.cursor) globalParams.set("cursor", globalPager.cursor);
  const globalItems = useRunCollection<Item>({
    scope: readScope,
    maxRows: 200,
    path: `${base}/search/items?${globalParams}`,
    enabled: admitted && activeTab === "search" && globalSettled,
    visible: admitted && globalSettled,
    reloadNonce,
    fallback: "Run-scoped item search could not be loaded.",
    onDenied: deny,
  });

  // Only user-authored search preferences are stored; response bodies never are.
  const savedQueriesKey = `share_sentinel_saved_queries_${session.user?.id || "anonymous"}_${projectId || "no-project"}_${runId || "default"}`;
  const [presets, changePresets] = useRunScopedState<{
    queries: SavedQuery[];
    label: string;
    error: string | null;
  }>(JSON.stringify([scope, savedQueriesKey]), { queries: [], label: "", error: null });
  useEffect(() => {
    if (!runId || !sessionReady) return;
    try {
      changePresets({ queries: parseSavedQueries(localStorage.getItem(savedQueriesKey)), error: null });
    } catch (error) {
      changePresets({
        queries: [],
        error: `${error instanceof Error ? error.message : "Saved search data could not be read."} Browser-local presets were ignored; you can create new ones.`,
      });
    }
  }, [scope, savedQueriesKey, runId]);
  const persist = (next: SavedQuery[]) => {
    const bounded = next.slice(-MAX_SAVED_QUERIES);
    try {
      localStorage.setItem(savedQueriesKey, JSON.stringify(bounded));
      changePresets({ queries: bounded, error: null });
      return true;
    } catch (error) {
      changePresets({
        error: `${error instanceof Error ? error.message : "Browser storage is unavailable."} The preset was not saved; keep this tab open or copy the query before leaving.`,
      });
      return false;
    }
  };
  const saveCurrentQuery = () => {
    const label = presets.label.trim();
    if (!label) {
      changePresets({ error: "Enter a preset name before saving this search." });
      return;
    }
    if (
      !filters.globalQuery.trim() &&
      !filters.globalExt.trim() &&
      !filters.globalProvider &&
      !filters.globalExposure &&
      !filters.globalIncludeDeleted
    ) {
      changePresets({
        error:
          "Enter a query or select at least one source, exposure, or deletion filter before saving a preset.",
      });
      return;
    }
    if (
      persist([
        ...presets.queries.filter(
          (query) => query.label.toLocaleLowerCase() !== label.toLocaleLowerCase(),
        ),
        {
          id: newSavedQueryId(presets.queries),
          label,
          q: filters.globalQuery,
          ext: filters.globalExt,
          provider: filters.globalProvider,
          exposure: filters.globalExposure,
          includeDeleted: filters.globalIncludeDeleted,
        },
      ])
    )
      changePresets({ label: "" });
  };
  const canNext = (next: string | null, pager: ReturnType<typeof useRunCursor>) =>
    !!next && next !== pager.cursor && !pager.history.includes(next) && pager.history.length < 99;
  return {
    ...filters,
    setEndpointSearch: (endpointSearch: string) => update({ endpointSearch }),
    setItemSearch: (itemSearch: string) => update({ itemSearch }),
    setPathPrefix: (pathPrefix: string) => update({ pathPrefix }),
    setGlobalQuery: (globalQuery: string) => update({ globalQuery }),
    setGlobalExt: (globalExt: string) => update({ globalExt }),
    setGlobalProvider: (globalProvider: string) => update({ globalProvider }),
    setGlobalExposure: (globalExposure: string) => update({ globalExposure }),
    setGlobalIncludeDeleted: (globalIncludeDeleted: boolean) => update({ globalIncludeDeleted }),
    endpoints: endpoints.rows,
    endpointsBusy: endpoints.busy || (admitted && activeTab === "explore" && !endpointSettled),
    endpointsError: endpoints.error,
    resources: resources.rows,
    resourcesLoading: resources.busy,
    resourcesError: resources.error,
    items: items.rows,
    itemsBusy: items.busy || (admitted && activeTab === "explore" && !itemsSettled),
    itemsError: items.error,
    globalItems: globalItems.rows,
    globalItemsBusy: globalItems.busy || (admitted && activeTab === "search" && !globalSettled),
    globalItemsError: globalItems.error,
    selectedEndpoint,
    selectedResource,
    selectedResourceRecord: resources.rows.find((row) => row.id === selectedResource) || null,
    selectEndpoint: (id: number) => setEndpointSelection({ key: endpoints.key, id }),
    setSelectedResource: (id: number) => setResourceSelection({ key: resources.key, id }),
    endpointPage: endpointPager.history.length + 1,
    firstEndpoint: endpointPager.reset,
    endpointNotice: runCursorNotice(endpoints.next, endpointPager),
    canPreviousEndpoint: !!endpointPager.history.length,
    canNextEndpoint: canNext(endpoints.next, endpointPager),
    nextEndpoint: () => {
      if (!endpoints.busy) endpointPager.next(endpoints.next);
    },
    previousEndpoint: endpointPager.previous,
    resourcePage: resourcePager.history.length + 1,
    firstResource: resourcePager.reset,
    resourceNotice: runCursorNotice(resources.next, resourcePager),
    canPreviousResource: !!resourcePager.history.length,
    canNextResource: canNext(resources.next, resourcePager),
    nextResource: () => {
      if (!resources.busy) resourcePager.next(resources.next);
    },
    previousResource: resourcePager.previous,
    itemPage: itemPager.history.length + 1,
    firstItem: itemPager.reset,
    itemNotice: runCursorNotice(items.next, itemPager),
    canPreviousItem: !!itemPager.history.length,
    canNextItem: canNext(items.next, itemPager),
    nextItem: () => {
      if (!items.busy) itemPager.next(items.next);
    },
    previousItem: itemPager.previous,
    globalPage: globalPager.history.length + 1,
    firstGlobal: globalPager.reset,
    globalNotice: runCursorNotice(globalItems.next, globalPager),
    canPreviousGlobal: !!globalPager.history.length,
    canNextGlobal: canNext(globalItems.next, globalPager),
    nextGlobal: () => {
      if (!globalItems.busy) globalPager.next(globalItems.next);
    },
    previousGlobal: globalPager.previous,
    savedQueries: presets.queries,
    savedQueryLabel: presets.label,
    savedQueryError: presets.error,
    setSavedQueryLabel: (label: string) => changePresets({ label, error: null }),
    setSavedQueryError: (error: string | null) => changePresets({ error }),
    saveCurrentQuery,
    removeSavedQuery: (id: string) => persist(presets.queries.filter((query) => query.id !== id)),
    applySavedQuery: (saved: SavedQuery) => {
      update({
        globalQuery: saved.q,
        globalExt: saved.ext,
        globalProvider: saved.provider,
        globalExposure: saved.exposure,
        globalIncludeDeleted: saved.includeDeleted,
      });
      changePresets({ error: null });
    },
    openIssueInSearch: (issue: RunIssue) =>
      update({
        globalQuery: issue.path || issue.resource_name || issue.endpoint_key || issue.code,
        globalExt: "",
        globalProvider: "",
        globalExposure: "",
        globalIncludeDeleted: false,
      }),
    accessError,
    retry: () => setRetryNonce((current) => current + 1),
  };
}

export type RunBrowserController = ReturnType<typeof useRunBrowser>;
