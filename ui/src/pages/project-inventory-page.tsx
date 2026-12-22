import { useSession, useSessionGeneration } from "@/lib/auth";
import { useInventoryListing, inventoryRequestDenied } from "@/lib/use-inventory-listing";
import { useInventoryFacets } from "@/lib/use-inventory-facets";
import { inventoryListingDsl } from "@/lib/inventory-view-query";
import { InventoryTable } from "@/components/inventory-table";
import type {
  RunOption,
  InventoryStats,
  InventoryResource,
  Tab,
  SelectedSharePointAssessment,
  SelectedAccessEvidence,
} from "@/lib/inventory-view";
import {
  DEFAULT_ITEM_COLUMNS,
  DEFAULT_RESOURCE_COLUMNS,
  DEFAULT_ENDPOINT_COLUMNS,
  ITEM_COLUMN_OPTIONS,
  RESOURCE_COLUMN_OPTIONS,
  ENDPOINT_COLUMN_OPTIONS,
} from "@/lib/inventory-view";
import { QUERYABLE_FIELDS, buildQueryFilterReflection, blankQueryFilterReflections, serializeInventoryGroups } from "@/lib/inventory-view-query";

import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";

import { AccessEvidencePanel } from "@/components/access-evidence-panel";
import { ColumnPicker } from "@/components/column-picker";
import { Dialog } from "@/components/dialog";
import { StatePanel } from "@/components/state-panel";
import { StatusBanner } from "@/components/status-banner";
import { apiFetch } from "@/lib/api";
import { useColumnPreference, useInventoryDensity } from "@/lib/use-inventory-preferences";
import { copyText } from "@/lib/clipboard";
import { parseInventoryQuery, type InventoryQueryClause, type InventoryQueryField, type InventoryQueryGroup } from "@/lib/inventory-query";
import {
  assessedIdentity,
  collectionContextProvider,
  collectionIsPartial,
  collectionLimitationLabel,
  collectionModeLabel,
  normalizedProvider,
  providerLabel,
} from "@/lib/provider-context";
import { API_BASE } from "@/lib/runtime-config";

type Project = { id: string; name: string };
type ProjectRoleStatus = "loading" | "ready" | "error";

type SavedInvestigationDefinition = {
  active_tab?: Tab;
  selected_run_ids?: string[];
  filters?: {
    query?: string;
    endpoint_filter?: string;
    share_filter?: string;
    path_prefix?: string;
    ext_filter?: string;
    resource_access?: string;
    provider_filter?: string;
    resource_type_filter?: string;
    item_type_filter?: string;
    exposure_filter?: string;
    include_deleted?: boolean;
  };
  applied_query?: string;
  draft_query?: string;
};
type SavedInvestigation = {
  id: string;
  project_id: string;
  created_by_user_id: string | null;
  name: string;
  description: string | null;
  target_tab: Tab;
  query_text: string;
  definition: SavedInvestigationDefinition | null;
  definition_available?: boolean;
  definition_unavailable_reason?: string | null;
  created_at: string;
  updated_at: string;
};
const MAX_EXPLICIT_RUN_SELECTIONS = 100;

function isTab(value: string): value is Tab {
  return value === "items" || value === "resources" || value === "endpoints";
}

const INVENTORY_TAB_COPY: Record<Tab, { label: string; description: string; emptyTitle: string; emptyBody: string }> = {
  items: {
    label: "Files & Folders",
    description: "Trace individual paths, file types, and storage hotspots across the selected project runs.",
    emptyTitle: "No files or folders match these filters.",
    emptyBody: "Broaden the guided filters, clear the run scope, or switch to the advanced query builder.",
  },
  resources: {
    label: "Resources",
    description: "Compare SMB shares, NFS exports, and SharePoint libraries with access and evidence-based exposure context.",
    emptyTitle: "No resources match these filters.",
    emptyBody: "Try a broader endpoint or access filter, or compare a different run scope.",
  },
  endpoints: {
    label: "Sites & Endpoints",
    description: "Review source scope as hosts or SharePoint sites, then pivot into the resources and items behind each source.",
    emptyTitle: "No sites or endpoints match these filters.",
    emptyBody: "Adjust the search terms or clear the run scope to widen the endpoint set.",
  },
};

const QUERY_FIELD_LABELS: Record<InventoryQueryField, string> = {
  search: "Search",
  endpoint: "Endpoint",
  share: "Share",
  path: "Path",
  ext: "Extension",
  access: "Compatibility Access",
  provider: "Source",
  source: "Run Source",
  resource_type: "Resource Type",
  item_type: "Item Type",
  file_archive_status: "File Archive State",
  exposure: "Exposure",
};

const FILTER_LABEL_CLASS = "text-xs font-semibold uppercase tracking-wider text-slate-500";
const FILTER_INPUT_CLASS =
  "mt-1 w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100 dark:placeholder:text-slate-500";
const FILTER_SELECT_CLASS =
  "mt-1 w-full rounded-xl border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100";

function readInitialSearchParam(name: string): string {
  if (typeof window === "undefined") return "";
  return new URLSearchParams(window.location.search).get(name) || "";
}

function readInitialTab(): Tab {
  const value = readInitialSearchParam("tab");
  return isTab(value) ? value : "items";
}

function normalizeRunSelection(values: string[]): string[] {
  return [...new Set(values.map((value) => value.trim()).filter(Boolean))].slice(0, MAX_EXPLICIT_RUN_SELECTIONS);
}

function readInitialRunSelection(): { ids: string[]; truncated: boolean } {
  const rawIds = readInitialSearchParam("runs")
    .split(",")
    .map((value) => value.trim())
    .filter(Boolean);
  const uniqueIds = [...new Set(rawIds)];
  return {
    ids: uniqueIds.slice(0, MAX_EXPLICIT_RUN_SELECTIONS),
    truncated: uniqueIds.length > MAX_EXPLICIT_RUN_SELECTIONS,
  };
}

function readInitialRuns(): string[] {
  return readInitialRunSelection().ids;
}

function readInitialAccessEvidence(): SelectedAccessEvidence | null {
  const runId = readInitialSearchParam("evidenceRun").trim();
  const resourceId = Number(readInitialSearchParam("evidenceResource"));
  if (!runId || !Number.isSafeInteger(resourceId) || resourceId <= 0) return null;
  return { runId, resourceId, resourceName: `Resource ${resourceId}` };
}

function useDebouncedValue<T>(value: T, delayMs: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delayMs);
    return () => window.clearTimeout(timer);
  }, [delayMs, value]);
  return debounced;
}

function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}

type PaginationMarker = number | "ellipsis";

function paginationMarkers(currentPage: number, hasNextPage: boolean): PaginationMarker[] {
  const visiblePages = new Set<number>([1, currentPage]);
  for (let page = Math.max(1, currentPage - 2); page < currentPage; page += 1) visiblePages.add(page);
  if (hasNextPage) visiblePages.add(currentPage + 1);
  const orderedPages = [...visiblePages].sort((left, right) => left - right);
  const markers: PaginationMarker[] = [];
  for (const page of orderedPages) {
    const previous = markers.at(-1);
    if (typeof previous === "number" && page - previous > 1) markers.push("ellipsis");
    markers.push(page);
  }
  return markers;
}

export function ProjectInventoryPage() {
  const { projectId } = useParams<{ projectId: string }>();
  const [, setSearchParams] = useSearchParams();
  const session = useSession();
  const securityGeneration = useSessionGeneration();
  const securityGenerationRef = useRef(securityGeneration);
  securityGenerationRef.current = securityGeneration;
  const sessionReady = session.status === "authenticated" && session.user?.is_active === true && session.user?.is_approved === true;
  const [roleGeneration, setRoleGeneration] = useState<number | null>(null);

  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const tableScrollRef = useRef<HTMLDivElement | null>(null);
  const copiedNoticeTimer = useRef<number | null>(null);
  const exportResetTimer = useRef<number | null>(null);
  const deletingInvestigationRef = useRef<string | null>(null);
  const initialDsl = useRef(readInitialSearchParam("queryDsl"));
  const projectIdRef = useRef(projectId);
  projectIdRef.current = projectId;

  const [project, setProject] = useState<Project | null>(null);
  const [projectRole, setProjectRole] = useState<string | null>(null);
  const [projectRoleStatus, setProjectRoleStatus] = useState<ProjectRoleStatus>(projectId ? "loading" : "error");
  const [runs, setRuns] = useState<RunOption[]>([]);
  const [runsLoaded, setRunsLoaded] = useState(false);
  const [runCatalogLimited, setRunCatalogLimited] = useState(false);
  const [selectedRunIds, setSelectedRunIds] = useState<string[]>(readInitialRuns);
  const [runScopeWarning, setRunScopeWarning] = useState<string | null>(() =>
    readInitialRunSelection().truncated
      ? `The URL selected more than ${MAX_EXPLICIT_RUN_SELECTIONS} runs. Only the first ${MAX_EXPLICIT_RUN_SELECTIONS} were applied.`
      : null,
  );

  const [activeTab, setActiveTab] = useState<Tab>(readInitialTab);
  const [query, setQuery] = useState(() => readInitialSearchParam("q"));
  const [endpointFilter, setEndpointFilter] = useState(() => readInitialSearchParam("endpoint"));
  const [shareFilter, setShareFilter] = useState(() => readInitialSearchParam("share"));
  const [pathPrefix, setPathPrefix] = useState(() => readInitialSearchParam("path"));
  const [extFilter, setExtFilter] = useState(() => readInitialSearchParam("ext"));
  const [resourceAccess, setResourceAccess] = useState(() => readInitialSearchParam("access"));
  const [providerFilter, setProviderFilter] = useState(() => readInitialSearchParam("provider"));
  const [resourceTypeFilter, setResourceTypeFilter] = useState(() => readInitialSearchParam("resourceType"));
  const [itemTypeFilter, setItemTypeFilter] = useState(() => readInitialSearchParam("itemType"));
  const [exposureFilter, setExposureFilter] = useState(() => readInitialSearchParam("exposure"));
  const [includeDeleted, setIncludeDeleted] = useState(() => readInitialSearchParam("includeDeleted") === "1");
  const [inventoryQueryInput, setInventoryQueryInput] = useState(initialDsl.current);
  const [appliedInventoryQuery, setAppliedInventoryQuery] = useState(initialDsl.current);
  const [appliedInventoryQueryGroups, setAppliedInventoryQueryGroups] = useState<InventoryQueryGroup[]>(() => {
    if (!initialDsl.current) return [];
    try {
      return parseInventoryQuery(initialDsl.current);
    } catch {
      return [];
    }
  });

  const [inventoryStats, setInventoryStats] = useState<InventoryStats | null>(null);


  const [error, setError] = useState<string | null>(null);
  const [exportingTab, setExportingTab] = useState<Tab | null>(null);
  const [refreshNonce, setRefreshNonce] = useState(0);
  const [projectContextNonce, setProjectContextNonce] = useState(0);
  const [queryError, setQueryError] = useState<string | null>(null);
  const savedInvestigationRead = useRef(0);
  const [savedInvestigations, setSavedInvestigations] = useState<SavedInvestigation[]>([]);
  const [savedInvestigationsTruncated, setSavedInvestigationsTruncated] = useState(false);
  const [savedInvestigationsMax, setSavedInvestigationsMax] = useState<number | null>(null);
  const [savedInvestigationsStatus, setSavedInvestigationsStatus] = useState<"loading" | "ready" | "error">("loading");
  const [savedInvestigationsError, setSavedInvestigationsError] = useState<string | null>(null);
  const [selectedInvestigationId, setSelectedInvestigationId] = useState<string | null>(null);
  const [investigationName, setInvestigationName] = useState("");
  const [investigationDescription, setInvestigationDescription] = useState("");
  const [savingInvestigation, setSavingInvestigation] = useState(false);
  const [deletingInvestigationId, setDeletingInvestigationId] = useState<string | null>(null);
  const { columns: itemColumns, setColumns: setItemColumns, toggle: toggleItemColumn, move: moveItemColumn, warning: itemPreferenceWarning } = useColumnPreference({
    storageKey: "share_sentinel_inventory_item_columns_v2", options: ITEM_COLUMN_OPTIONS, fallback: DEFAULT_ITEM_COLUMNS,
    legacyStorageKey: "share_sentinel_inventory_item_columns", migrationDefaults: ["is_dir", "connection"],
  });
  const { columns: resourceColumns, setColumns: setResourceColumns, toggle: toggleResourceColumn, move: moveResourceColumn, warning: resourcePreferenceWarning } = useColumnPreference({
    storageKey: "share_sentinel_inventory_resource_columns_v3", options: RESOURCE_COLUMN_OPTIONS, fallback: DEFAULT_RESOURCE_COLUMNS,
    legacyStorageKey: "share_sentinel_inventory_resource_columns_v2", migrationDefaults: ["assessment"],
  });
  const { columns: endpointColumns, setColumns: setEndpointColumns, toggle: toggleEndpointColumn, move: moveEndpointColumn, warning: endpointPreferenceWarning } = useColumnPreference({
    storageKey: "share_sentinel_inventory_endpoint_columns_v3", options: ENDPOINT_COLUMN_OPTIONS, fallback: DEFAULT_ENDPOINT_COLUMNS,
    legacyStorageKey: "share_sentinel_inventory_endpoint_columns_v2", migrationDefaults: ["assessment"],
  });
  const [showAdvancedQuery, setShowAdvancedQuery] = useState(false);
  const [showGuidedFilters, setShowGuidedFilters] = useState(() =>
    [
      readInitialSearchParam("endpoint"),
      readInitialSearchParam("share"),
      readInitialSearchParam("path"),
      readInitialSearchParam("ext"),
      readInitialSearchParam("access"),
      readInitialSearchParam("provider"),
      readInitialSearchParam("resourceType"),
      readInitialSearchParam("itemType"),
      readInitialSearchParam("exposure"),
    ].some(Boolean),
  );
  const [showViewsDialog, setShowViewsDialog] = useState(false);
  const [selectedSharePointAssessment, setSelectedSharePointAssessment] = useState<SelectedSharePointAssessment | null>(null);
  const [selectedAccessEvidence, setSelectedAccessEvidence] = useState<SelectedAccessEvidence | null>(readInitialAccessEvidence);
  const { density, setDensity, warning: densityPreferenceWarning } = useInventoryDensity();
  const preferenceWarning = itemPreferenceWarning || resourcePreferenceWarning || endpointPreferenceWarning || densityPreferenceWarning;
  const [copiedNotice, setCopiedNotice] = useState<string | null>(null);

  const runIdsParam = useMemo(() => selectedRunIds.join(","), [selectedRunIds]);
  const debouncedQuery = useDebouncedValue(query, 300);
  const debouncedEndpointFilter = useDebouncedValue(endpointFilter, 300);
  const debouncedShareFilter = useDebouncedValue(shareFilter, 300);
  const debouncedPathPrefix = useDebouncedValue(pathPrefix, 300);
  const debouncedExtFilter = useDebouncedValue(extFilter, 300);
  const debouncedResourceAccess = useDebouncedValue(resourceAccess, 150);
  const debouncedProviderFilter = useDebouncedValue(providerFilter, 150);
  const debouncedResourceTypeFilter = useDebouncedValue(resourceTypeFilter, 150);
  const debouncedItemTypeFilter = useDebouncedValue(itemTypeFilter, 150);
  const debouncedExposureFilter = useDebouncedValue(exposureFilter, 150);
  const queryModeActive = appliedInventoryQuery.trim().length > 0;
  const listingDsl = inventoryListingDsl(appliedInventoryQuery, {
    query: debouncedQuery, endpoint: debouncedEndpointFilter, share: debouncedShareFilter,
    path: debouncedPathPrefix, ext: debouncedExtFilter, access: debouncedResourceAccess,
    provider: debouncedProviderFilter, resourceType: debouncedResourceTypeFilter,
    itemType: debouncedItemTypeFilter, exposure: debouncedExposureFilter,
  });
  const listing = useInventoryListing({
    scope: { projectId: projectId || "", generation: securityGeneration, tab: activeTab,
      dsl: listingDsl, runIds: runIdsParam, includeDeleted },
    enabled: sessionReady, refreshNonce,
    onPageChange: () => tableScrollRef.current?.scrollTo({ top: 0 }),
  });
  const { items, resources, endpoints, cursorHistory, nextCursor, paginationNotice, loading: inventoryLoading,
    error: inventoryError, lastLoadedAt, moveNext, movePrev, moveToPage } = listing;
  const facets = useInventoryFacets({ projectId: projectId || "", generation: securityGeneration,
    runIds: runIdsParam, enabled: sessionReady && !listing.denied && activeTab === "items" && showGuidedFilters, onAccessDenied: listing.withdraw });
  const { extensions, countsLowerBound: extensionCountsLowerBound } = facets;
  const pageError = error || facets.error;
  const canImport = roleGeneration === securityGeneration && (projectRole === "operator" || projectRole === "admin");

  const hasSavedInvestigationWriteRole = projectRoleStatus === "ready" && canImport;
  const canManageSavedInvestigations = hasSavedInvestigationWriteRole && savedInvestigationsStatus === "ready";
  const queryFilterReflections = useMemo(() => {
    if (!queryModeActive) return blankQueryFilterReflections();
    const reflections = blankQueryFilterReflections();
    for (const field of QUERYABLE_FIELDS) {
      reflections[field] = buildQueryFilterReflection(appliedInventoryQueryGroups, field);
    }
    return reflections;
  }, [appliedInventoryQueryGroups, queryModeActive]);
  const activeResultCount = activeTab === "items" ? items.length : activeTab === "resources" ? resources.length : endpoints.length;
  const activeColumnCount = activeTab === "items" ? itemColumns.length : activeTab === "resources" ? resourceColumns.length : endpointColumns.length;
  const activeRunCount = selectedRunIds.length;
  const savedInvestigationCreateBlocked =
    savedInvestigationsTruncated ||
    (savedInvestigationsMax !== null && savedInvestigations.length >= savedInvestigationsMax);
  const includeDeletedApplies = activeTab === "items" && includeDeleted;
  const hasGuidedFilters =
    [query, endpointFilter, shareFilter, pathPrefix, extFilter, resourceAccess, providerFilter, resourceTypeFilter, itemTypeFilter, exposureFilter].some((value) => value.trim()) ||
    includeDeletedApplies;
  const hasActiveFilters = queryModeActive || hasGuidedFilters || selectedRunIds.length > 0;
  const eligibleRuns = useMemo(() => runs.filter((run) => run.status === "COMPLETE" || run.status === "INGESTING"), [runs]);
  const selectedRunsOutsideCatalog = useMemo(() => {
    if (!runsLoaded) return [];
    const catalogIds = new Set(runs.map((run) => run.id));
    return selectedRunIds.filter((id) => !catalogIds.has(id));
  }, [runs, runsLoaded, selectedRunIds]);
  const partialRunCount =
    selectedRunIds.length > 0
      ? eligibleRuns.filter((run) => selectedRunIds.includes(run.id) && run.status === "INGESTING").length
      : inventoryStats?.runs_ingesting || 0;
  const unavailableRunCount = runs.length - eligibleRuns.length;
  const contextScopedRuns = selectedRunIds.length > 0 ? eligibleRuns.filter((run) => selectedRunIds.includes(run.id)) : eligibleRuns;
  const scopedSharePointRuns = contextScopedRuns.filter((run) => collectionContextProvider(run.collection_context) === "sharepoint");
  const scopedCollectionModes = new Set(
    scopedSharePointRuns
      .map((run) => run.collection_context?.collection_mode)
      .filter((mode): mode is string => typeof mode === "string" && mode.length > 0),
  );
  const mixedSharePointPerspectives = scopedCollectionModes.has("tenant_inventory") && scopedCollectionModes.has("delegated_user_view");
  const incompleteCollectionRunCount = contextScopedRuns.filter((run) => collectionIsPartial(run.collection_context)).length;
  const delegatedIdentities = [
    ...new Set(
      scopedSharePointRuns
        .filter((run) => run.collection_context?.collection_mode === "delegated_user_view")
        .map((run) => assessedIdentity(run.collection_context))
        .filter((identity): identity is string => !!identity),
    ),
  ];

  function clearAppliedInventoryQuery() {
    setAppliedInventoryQuery("");
    setAppliedInventoryQueryGroups([]);
    setQueryError(null);
  }

  function applyParsedInventoryQuery(groups: InventoryQueryGroup[], raw: string) {
    const reflections = blankQueryFilterReflections();
    for (const field of QUERYABLE_FIELDS) {
      reflections[field] = buildQueryFilterReflection(groups, field);
    }

    setAppliedInventoryQuery(raw.trim());
    setAppliedInventoryQueryGroups(groups);
    setQuery(reflections.search.value);
    setEndpointFilter(reflections.endpoint.value);
    setShareFilter(reflections.share.value);
    setPathPrefix(reflections.path.value);
    setExtFilter(reflections.ext.selectValue);
    setResourceAccess(reflections.access.selectValue);
    setProviderFilter(reflections.provider.selectValue);
    setResourceTypeFilter(reflections.resource_type.selectValue);
    setItemTypeFilter(reflections.item_type.selectValue);
    setExposureFilter(reflections.exposure.selectValue);
    setQueryError(null);
  }

  function handleInventoryQueryApply() {
    if (!inventoryQueryInput.trim()) {
      clearAppliedInventoryQuery();
      clearSimpleFilters();
      return;
    }
    try {
      const groups = parseInventoryQuery(inventoryQueryInput);
      applyParsedInventoryQuery(groups, inventoryQueryInput);
    } catch (err) {
      setQueryError(err instanceof Error ? err.message : "Invalid inventory query.");
    }
  }

  function handleSimpleFilterChange<T>(setter: (value: T) => void, value: T) {
    if (queryModeActive) {
      clearAppliedInventoryQuery();
      clearSimpleFilters();
      setInventoryQueryInput("");
    }
    setter(value);
  }

  function clearSimpleFilters() {
    setQuery("");
    setEndpointFilter("");
    setShareFilter("");
    setPathPrefix("");
    setExtFilter("");
    setResourceAccess("");
    setProviderFilter("");
    setResourceTypeFilter("");
    setItemTypeFilter("");
    setExposureFilter("");
    setIncludeDeleted(false);
  }

  function clearFieldFilters() {
    clearSimpleFilters();
    setInventoryQueryInput("");
    clearAppliedInventoryQuery();
  }

  function clearAllFilters() {
    clearFieldFilters();
    setSelectedRunIds([]);
  }

  function guidedFilterGroups(): InventoryQueryGroup[] {
    const group: InventoryQueryGroup = [];
    if (query.trim()) group.push({ field: "search", operator: "contains", value: query.trim(), negated: false });
    if (endpointFilter.trim()) group.push({ field: "endpoint", operator: "contains", value: endpointFilter.trim(), negated: false });
    if (shareFilter.trim()) group.push({ field: "share", operator: "contains", value: shareFilter.trim(), negated: false });
    if (pathPrefix.trim()) group.push({ field: "path", operator: "startswith", value: pathPrefix.trim(), negated: false });
    if (extFilter.trim()) group.push({ field: "ext", operator: "equals", value: extFilter.trim(), negated: false });
    if (resourceAccess.trim()) group.push({ field: "access", operator: "equals", value: resourceAccess.trim(), negated: false });
    if (providerFilter.trim()) group.push({ field: "provider", operator: "equals", value: providerFilter.trim(), negated: false });
    if (resourceTypeFilter.trim()) group.push({ field: "resource_type", operator: "equals", value: resourceTypeFilter.trim(), negated: false });
    if (itemTypeFilter.trim()) group.push({ field: "item_type", operator: "equals", value: itemTypeFilter.trim(), negated: false });
    if (exposureFilter.trim()) group.push({ field: "exposure", operator: "equals", value: exposureFilter.trim(), negated: false });
    return group.length > 0 ? [group] : [];
  }

  function applyCellFilter(field: InventoryQueryField, value: string, negated: boolean) {
    const baseGroups = queryModeActive ? appliedInventoryQueryGroups : guidedFilterGroups();
    const clause: InventoryQueryClause = { field, operator: "equals", value, negated };
    const nextGroups = baseGroups.length > 0 ? baseGroups.map((group) => [...group, clause]) : [[clause]];
    const serialized = serializeInventoryGroups(nextGroups);
    if (!serialized) {
      setQueryError("This value is empty after normalization and cannot be used as a filter.");
      return;
    }
    setInventoryQueryInput(serialized);
    applyParsedInventoryQuery(nextGroups, serialized);
  }

  function removeAppliedQueryField(field: InventoryQueryField) {
    const nextGroups = appliedInventoryQueryGroups.map((group) => group.filter((clause) => clause.field !== field)).filter((group) => group.length > 0);
    const serialized = serializeInventoryGroups(nextGroups);
    if (serialized === null) {
      setQueryError("The remaining query could not be represented safely.");
      return;
    }
    if (!serialized) {
      setInventoryQueryInput("");
      clearAppliedInventoryQuery();
      clearFilterField(field);
      return;
    }
    setInventoryQueryInput(serialized);
    applyParsedInventoryQuery(nextGroups, serialized);
  }

  function clearFilterField(field: InventoryQueryField) {
    if (field === "search") setQuery("");
    if (field === "endpoint") setEndpointFilter("");
    if (field === "share") setShareFilter("");
    if (field === "path") setPathPrefix("");
    if (field === "ext") setExtFilter("");
    if (field === "access") setResourceAccess("");
    if (field === "provider") setProviderFilter("");
    if (field === "resource_type") setResourceTypeFilter("");
    if (field === "item_type") setItemTypeFilter("");
    if (field === "exposure") setExposureFilter("");
  }

  function showActionNotice(message: string) {
    setCopiedNotice(message);
    if (copiedNoticeTimer.current) window.clearTimeout(copiedNoticeTimer.current);
    copiedNoticeTimer.current = window.setTimeout(() => setCopiedNotice(null), 2400);
  }

  async function copyExactValue(value: string, label: string) {
    try {
      await copyText(value);
      showActionNotice(`${label} copied`);
    } catch {
      showActionNotice("Copy failed. Select the value and copy it manually.");
    }
  }

  function viewCollectedResourceItems(row: InventoryResource) {
    const provider = normalizedProvider(row.provider, row.share_type, row.resource_type);
    const groups: InventoryQueryGroup[] = [[
      { field: "provider", operator: "equals", value: provider, negated: false },
      { field: "endpoint", operator: "equals", value: row.endpoint_key, negated: false },
      { field: "share", operator: "equals", value: row.name, negated: false },
    ]];
    const serialized = serializeInventoryGroups(groups);
    if (!serialized) {
      setQueryError("The selected resource could not be represented as an exact inventory query.");
      return;
    }
    setSelectedSharePointAssessment(null);
    setActiveTab("items");
    setSelectedRunIds([row.run_id]);
    setRunScopeWarning(null);
    setIncludeDeleted(false);
    setInventoryQueryInput(serialized);
    applyParsedInventoryQuery(groups, serialized);
    window.requestAnimationFrame(() => tableScrollRef.current?.scrollTo({ top: 0 }));
  }

  async function exportInventoryCsv() {
    if (!projectId || exportingTab || listing.denied || !sessionReady) return;
    const targetTab = activeTab;
    const targetProjectId = projectId;
    const targetGeneration = securityGeneration;
    setExportingTab(targetTab);
    try {
      // Refresh an expired access cookie before handing the large response to the
      // browser's native downloader, which cannot use apiFetch's retry flow itself.
      await apiFetch("/auth/me");
      if (!currentProject(targetProjectId, targetGeneration)) return;

      const queryParams = new URLSearchParams({ tab: targetTab });
      if (runIdsParam) queryParams.set("run_ids", runIdsParam);
      if (targetTab === "items" && includeDeleted) queryParams.set("include_deleted", "true");
      const queryDsl = queryModeActive
        ? appliedInventoryQuery.trim()
        : serializeInventoryGroups(guidedFilterGroups());
      if (queryDsl) queryParams.set("query_dsl", queryDsl);

      // A native browser download streams the response to disk. Fetching a Blob here
      // would retain the entire enterprise inventory in the browser's memory.
      const link = document.createElement("a");
      link.href = `${API_BASE}/projects/${encodeURIComponent(targetProjectId)}/inventory/export.csv?${queryParams.toString()}`;
      link.download = `share-sentinel-${targetTab}.csv`;
      link.hidden = true;
      document.body.appendChild(link);
      link.click();
      link.remove();
      showActionNotice(`${INVENTORY_TAB_COPY[targetTab].label} CSV export started`);

      if (exportResetTimer.current) window.clearTimeout(exportResetTimer.current);
      exportResetTimer.current = window.setTimeout(() => {
        if (!currentProject(targetProjectId, targetGeneration)) return;
        setExportingTab((current) => (current === targetTab ? null : current));
        exportResetTimer.current = null;
      }, 750);
    } catch (err) {
      if (!currentProject(targetProjectId, targetGeneration)) return;
      withdrawProjectAccess(err, targetProjectId, targetGeneration);
      setExportingTab((current) => (current === targetTab ? null : current));
      if (!isAbortError(err)) {
        showActionNotice("CSV export could not start. Check your connection and try again.");
      }
    }
  }

  function currentInvestigationSummary(): string {
    if (appliedInventoryQuery.trim()) return appliedInventoryQuery.trim();
    return [
      query.trim() ? `search:${query.trim()}` : null,
      endpointFilter.trim() ? `endpoint:${endpointFilter.trim()}` : null,
      shareFilter.trim() ? `share:${shareFilter.trim()}` : null,
      pathPrefix.trim() ? `path:${pathPrefix.trim()}` : null,
      extFilter.trim() ? `ext:${extFilter.trim()}` : null,
      resourceAccess.trim() ? `access:${resourceAccess.trim()}` : null,
      providerFilter.trim() ? `provider:${providerFilter.trim()}` : null,
      resourceTypeFilter.trim() ? `resource_type:${resourceTypeFilter.trim()}` : null,
      itemTypeFilter.trim() ? `item_type:${itemTypeFilter.trim()}` : null,
      exposureFilter.trim() ? `exposure:${exposureFilter.trim()}` : null,
      includeDeleted ? "include:deleted" : null,
    ]
      .filter(Boolean)
      .join(" ");
  }

  function currentInvestigationDefinition(): SavedInvestigationDefinition {
    return {
      active_tab: activeTab,
      selected_run_ids: selectedRunIds,
      filters: {
        query,
        endpoint_filter: endpointFilter,
        share_filter: shareFilter,
        path_prefix: pathPrefix,
        ext_filter: extFilter,
        resource_access: resourceAccess,
        provider_filter: providerFilter,
        resource_type_filter: resourceTypeFilter,
        item_type_filter: itemTypeFilter,
        exposure_filter: exposureFilter,
        include_deleted: includeDeleted,
      },
      applied_query: appliedInventoryQuery.trim(),
      draft_query: inventoryQueryInput.trim(),
    };
  }

  async function refreshSavedInvestigations(
    nextSelectedId?: string | null,
    signal?: AbortSignal,
    expectedProjectId: string | undefined = projectId,
    expectedGeneration = securityGeneration,
  ) {
    if (!expectedProjectId || !currentProject(expectedProjectId, expectedGeneration)) return;
    const requestId = ++savedInvestigationRead.current;
    setSavedInvestigationsStatus("loading");
    setSavedInvestigationsError(null);
    try {
      const data = await apiFetch(`/projects/${expectedProjectId}/inventory/investigations`, { signal });
      if (signal?.aborted || savedInvestigationRead.current !== requestId || !currentProject(expectedProjectId, expectedGeneration)) return;
      const items = ((data?.items || []) as SavedInvestigation[]).map((item) => {
        const definitionAvailable = item.definition_available !== false && typeof item.definition === "object" && item.definition !== null;
        return {
          ...item,
          target_tab: isTab(item.target_tab) ? item.target_tab : "items",
          definition: definitionAvailable ? item.definition : null,
          definition_available: definitionAvailable,
          definition_unavailable_reason: definitionAvailable ? null : item.definition_unavailable_reason || "legacy_definition_invalid",
        };
      });
      setSavedInvestigations(items);
      setSavedInvestigationsTruncated(data?.truncated === true);
      const reportedMax = Number(data?.max_items);
      setSavedInvestigationsMax(
        Number.isInteger(reportedMax) && reportedMax > 0 && reportedMax <= 5000 ? reportedMax : null,
      );
      setSavedInvestigationsStatus("ready");
      if (nextSelectedId !== undefined) {
        setSelectedInvestigationId(items.some((item) => item.id === nextSelectedId) ? nextSelectedId : null);
        return;
      }
      setSelectedInvestigationId((current) => (current && items.some((item) => item.id === current) ? current : null));
    } catch (err) {
      if (!signal?.aborted && savedInvestigationRead.current === requestId && currentProject(expectedProjectId, expectedGeneration)) {
        withdrawProjectAccess(err, expectedProjectId, expectedGeneration);
        setSavedInvestigationsStatus("error");
        setSavedInvestigationsError(
          err instanceof Error ? err.message : "The shared-view list could not be loaded.",
        );
      }
      throw err;
    }
  }

  function applySavedInvestigation(investigation: SavedInvestigation) {
    if (investigation.definition_available === false || !investigation.definition) {
      setError(
        "This legacy saved view cannot be opened because its definition exceeds current safety limits or is invalid. A project operator can delete it and save a replacement.",
      );
      return;
    }
    const definition = investigation.definition || {};
    const targetTab: Tab = isTab(definition.active_tab || "") ? definition.active_tab || investigation.target_tab : investigation.target_tab;
    const filters = typeof definition.filters === "object" && definition.filters ? definition.filters : {};
    const appliedQuery = typeof definition.applied_query === "string" ? definition.applied_query.trim() : "";
    const draftQuery =
      typeof definition.draft_query === "string" && definition.draft_query.trim().length > 0
        ? definition.draft_query
        : appliedQuery;
    const rawSelectedRuns = Array.isArray(definition.selected_run_ids)
      ? definition.selected_run_ids.filter((value): value is string => typeof value === "string")
      : [];
    const uniqueSelectedRuns = [...new Set(rawSelectedRuns.map((value) => value.trim()).filter(Boolean))];
    const selectedRuns = normalizeRunSelection(uniqueSelectedRuns);

    setActiveTab(targetTab);
    setSelectedRunIds(selectedRuns);
    setRunScopeWarning(
      uniqueSelectedRuns.length > MAX_EXPLICIT_RUN_SELECTIONS
        ? `This saved view referenced more than ${MAX_EXPLICIT_RUN_SELECTIONS} runs. Only the first ${MAX_EXPLICIT_RUN_SELECTIONS} were applied; save the view again to update it.`
        : null,
    );
    setQuery(typeof filters.query === "string" ? filters.query : "");
    setEndpointFilter(typeof filters.endpoint_filter === "string" ? filters.endpoint_filter : "");
    setShareFilter(typeof filters.share_filter === "string" ? filters.share_filter : "");
    setPathPrefix(typeof filters.path_prefix === "string" ? filters.path_prefix : "");
    setExtFilter(typeof filters.ext_filter === "string" ? filters.ext_filter : "");
    setResourceAccess(typeof filters.resource_access === "string" ? filters.resource_access : "");
    setProviderFilter(typeof filters.provider_filter === "string" ? filters.provider_filter : "");
    setResourceTypeFilter(typeof filters.resource_type_filter === "string" ? filters.resource_type_filter : "");
    setItemTypeFilter(typeof filters.item_type_filter === "string" ? filters.item_type_filter : "");
    setExposureFilter(typeof filters.exposure_filter === "string" ? filters.exposure_filter : "");
    setIncludeDeleted(filters.include_deleted === true);
    setInventoryQueryInput(draftQuery);
    setSelectedInvestigationId(investigation.id);
    setInvestigationName(investigation.name);
    setInvestigationDescription(investigation.description || "");
    setError(null);

    if (!appliedQuery) {
      clearAppliedInventoryQuery();
      return;
    }
    try {
      const groups = parseInventoryQuery(appliedQuery);
      applyParsedInventoryQuery(groups, appliedQuery);
    } catch (err) {
      clearAppliedInventoryQuery();
      setQueryError(err instanceof Error ? err.message : "Saved investigation query is invalid.");
    }
  }

  async function saveInvestigation() {
    if (!projectId) return;
    if (!canManageSavedInvestigations) {
      setError(
        hasSavedInvestigationWriteRole && savedInvestigationsStatus !== "ready"
          ? "Reload the shared-view list before saving. Changes stay disabled while its current state is unavailable."
          : projectRoleStatus === "loading"
          ? "Wait until project permissions are confirmed before saving a shared view."
          : "Saved views are read-only for project viewers. Ask an operator or administrator to save this view.",
      );
      return;
    }
    const targetProjectId = projectId;
    const targetGeneration = securityGeneration;
    const name = investigationName.trim();
    if (!name) {
      setError("Name the shared investigation before saving it.");
      return;
    }

    setSavingInvestigation(true);
    setError(null);
    try {
      const created = (await apiFetch(`/projects/${targetProjectId}/inventory/investigations`, {
        method: "POST",
        body: JSON.stringify({
          name,
          description: investigationDescription.trim() || null,
          target_tab: activeTab,
          query_text: currentInvestigationSummary(),
          definition: currentInvestigationDefinition(),
        }),
      })) as SavedInvestigation;
      if (!currentProject(targetProjectId, targetGeneration)) return;
      setSavedInvestigations((current) => [created, ...current.filter((item) => item.id !== created.id)]);
      setSelectedInvestigationId(created.id);
      try {
        await refreshSavedInvestigations(created.id, undefined, targetProjectId);
      } catch (refreshError) {
        if (currentProject(targetProjectId, targetGeneration)) {
          setError(
            `View saved, but the shared list could not be refreshed. Retry the page before making another change. ${
              refreshError instanceof Error ? refreshError.message : "The refresh request failed."
            }`,
          );
        }
      }
    } catch (err) {
      if (currentProject(targetProjectId, targetGeneration)) {
        withdrawProjectAccess(err, targetProjectId, targetGeneration);
        setError(err instanceof Error ? err.message : "Failed to save investigation.");
      }
    } finally {
      if (currentProject(targetProjectId, targetGeneration)) setSavingInvestigation(false);
    }
  }

  async function updateInvestigation() {
    if (!projectId || !selectedInvestigationId) return;
    if (!canManageSavedInvestigations) {
      setError(
        hasSavedInvestigationWriteRole && savedInvestigationsStatus !== "ready"
          ? "Reload the shared-view list before updating. Changes stay disabled while its current state is unavailable."
          : "Saved views are read-only for project viewers. Ask an operator or administrator to update this view.",
      );
      return;
    }
    const targetProjectId = projectId;
    const targetGeneration = securityGeneration;
    const targetInvestigationId = selectedInvestigationId;
    const selectedInvestigation = savedInvestigations.find(
      (item) => item.id === targetInvestigationId,
    );
    if (!selectedInvestigation) {
      setSavedInvestigationsStatus("error");
      setSavedInvestigationsError("The selected view is no longer in the loaded list.");
      setError("Reload shared views before updating. Your current filter draft is preserved.");
      return;
    }
    const name = investigationName.trim();
    if (!name) {
      setError("Name the shared investigation before updating it.");
      return;
    }

    setSavingInvestigation(true);
    setError(null);
    try {
      const updated = (await apiFetch(`/projects/${targetProjectId}/inventory/investigations/${targetInvestigationId}`, {
        method: "PATCH",
        body: JSON.stringify({
          expected_updated_at: selectedInvestigation.updated_at,
          name,
          description: investigationDescription.trim() || null,
          target_tab: activeTab,
          query_text: currentInvestigationSummary(),
          definition: currentInvestigationDefinition(),
        }),
      })) as SavedInvestigation;
      if (!currentProject(targetProjectId, targetGeneration)) return;
      setSavedInvestigations((current) =>
        current.map((item) => (item.id === targetInvestigationId ? updated : item)),
      );
      try {
        await refreshSavedInvestigations(targetInvestigationId, undefined, targetProjectId);
      } catch (refreshError) {
        if (currentProject(targetProjectId, targetGeneration)) {
          setError(
            `View updated, but the shared list could not be refreshed. Retry the page before making another change. ${
              refreshError instanceof Error ? refreshError.message : "The refresh request failed."
            }`,
          );
        }
      }
    } catch (err) {
      if (currentProject(targetProjectId, targetGeneration)) {
        withdrawProjectAccess(err, targetProjectId, targetGeneration);
        const message = err instanceof Error ? err.message : "Failed to update investigation.";
        setSavedInvestigationsStatus("error");
        setSavedInvestigationsError(
          `${message} Reload the shared-view list before retrying; your current filter draft is preserved.`,
        );
        setError(`${message} Your draft is preserved. Reload shared views before retrying.`);
      }
    } finally {
      if (currentProject(targetProjectId, targetGeneration)) setSavingInvestigation(false);
    }
  }

  async function deleteInvestigation(investigation: SavedInvestigation) {
    if (!projectId || deletingInvestigationRef.current) return;
    if (!canManageSavedInvestigations) {
      setError(
        hasSavedInvestigationWriteRole && savedInvestigationsStatus !== "ready"
          ? "Reload the shared-view list before deleting. Changes stay disabled while its current state is unavailable."
          : "Saved views are read-only for project viewers. Ask an operator or administrator to delete this view.",
      );
      return;
    }
    const targetProjectId = projectId;
    const targetGeneration = securityGeneration;
    if (!window.confirm(`Delete shared investigation "${investigation.name}"?`)) {
      return;
    }

    deletingInvestigationRef.current = investigation.id;
    setDeletingInvestigationId(investigation.id);
    setError(null);
    try {
      const expectedUpdatedAt = encodeURIComponent(investigation.updated_at);
      await apiFetch(`/projects/${targetProjectId}/inventory/investigations/${investigation.id}?expected_updated_at=${expectedUpdatedAt}`, {
        method: "DELETE",
      });
      if (!currentProject(targetProjectId, targetGeneration)) return;
      setSavedInvestigations((current) => current.filter((item) => item.id !== investigation.id));
      if (investigation.id === selectedInvestigationId) {
        setSelectedInvestigationId(null);
        setInvestigationName("");
        setInvestigationDescription("");
      }
      try {
        await refreshSavedInvestigations(
          investigation.id === selectedInvestigationId ? null : undefined,
          undefined,
          targetProjectId,
        );
      } catch (refreshError) {
        if (currentProject(targetProjectId, targetGeneration)) {
          setError(
            `View deleted, but the shared list could not be refreshed. Retry the page before making another change. ${
              refreshError instanceof Error ? refreshError.message : "The refresh request failed."
            }`,
          );
        }
      }
    } catch (err) {
      if (currentProject(targetProjectId, targetGeneration)) {
        withdrawProjectAccess(err, targetProjectId, targetGeneration);
        const message = err instanceof Error ? err.message : "Failed to delete investigation.";
        setSavedInvestigationsStatus("error");
        setSavedInvestigationsError(`${message} Reload the shared-view list before retrying.`);
        setError(`${message} The view was not removed. Reload shared views before retrying.`);
      }
    } finally {
      if (currentProject(targetProjectId, targetGeneration)) {
        if (deletingInvestigationRef.current === investigation.id) deletingInvestigationRef.current = null;
        setDeletingInvestigationId(null);
      }
    }
  }

  useEffect(() => {
    const next = new URLSearchParams();
    if (activeTab !== "items") next.set("tab", activeTab);
    if (selectedRunIds.length > 0) next.set("runs", selectedRunIds.join(","));
    if (queryModeActive) {
      next.set("queryDsl", appliedInventoryQuery.trim());
    } else {
      if (query.trim()) next.set("q", query.trim());
      if (endpointFilter.trim()) next.set("endpoint", endpointFilter.trim());
      if (shareFilter.trim()) next.set("share", shareFilter.trim());
      if (pathPrefix.trim()) next.set("path", pathPrefix.trim());
      if (extFilter.trim()) next.set("ext", extFilter.trim());
      if (resourceAccess.trim()) next.set("access", resourceAccess.trim());
      if (providerFilter.trim()) next.set("provider", providerFilter.trim());
      if (resourceTypeFilter.trim()) next.set("resourceType", resourceTypeFilter.trim());
      if (itemTypeFilter.trim()) next.set("itemType", itemTypeFilter.trim());
      if (exposureFilter.trim()) next.set("exposure", exposureFilter.trim());
    }
    if (includeDeleted) next.set("includeDeleted", "1");
    if (selectedAccessEvidence) {
      next.set("evidenceRun", selectedAccessEvidence.runId);
      next.set("evidenceResource", String(selectedAccessEvidence.resourceId));
    }
    setSearchParams(next, { replace: true });
  }, [activeTab, appliedInventoryQuery, endpointFilter, exposureFilter, extFilter, includeDeleted, itemTypeFilter, pathPrefix, providerFilter, query, queryModeActive, resourceAccess, resourceTypeFilter, selectedAccessEvidence, selectedRunIds, setSearchParams, shareFilter]);

  useEffect(() => {
    const handleKeyboardShortcut = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      const typing = !!target?.closest("input, textarea, select, [contenteditable='true']");
      if (event.key === "/" && !typing && !event.metaKey && !event.ctrlKey && !event.altKey) {
        event.preventDefault();
        searchInputRef.current?.focus();
      }
    };
    window.addEventListener("keydown", handleKeyboardShortcut);
    return () => window.removeEventListener("keydown", handleKeyboardShortcut);
  }, []);

  useEffect(
    () => () => {
      if (copiedNoticeTimer.current) window.clearTimeout(copiedNoticeTimer.current);
      if (exportResetTimer.current) window.clearTimeout(exportResetTimer.current);
    },
    [],
  );

  useEffect(() => {
    if (!initialDsl.current) return;
    try {
      parseInventoryQuery(initialDsl.current);
    } catch (err) {
      setQueryError(err instanceof Error ? err.message : "The inventory query in this URL is invalid.");
      setAppliedInventoryQuery("");
      setAppliedInventoryQueryGroups([]);
    }
  }, []);

  useEffect(() => {
    if (queryModeActive || queryError) {
      setShowAdvancedQuery(true);
    }
  }, [queryError, queryModeActive]);

  useEffect(() => {
    if (!projectId || !sessionReady || listing.denied) return;
    let cancelled = false;
    const controller = new AbortController();
    if (exportResetTimer.current) window.clearTimeout(exportResetTimer.current);
    exportResetTimer.current = null;
    setExportingTab(null);
    setProject(null);
    setRuns([]);
    setRunsLoaded(false);
    setRunCatalogLimited(false);
    const initialRunSelection = readInitialRunSelection();
    setSelectedRunIds(initialRunSelection.ids);
    setRunScopeWarning(
      initialRunSelection.truncated
        ? `The URL selected more than ${MAX_EXPLICIT_RUN_SELECTIONS} runs. Only the first ${MAX_EXPLICIT_RUN_SELECTIONS} were applied.`
        : null,
    );
    setInventoryStats(null);
    setSavedInvestigations([]);
    setSavedInvestigationsTruncated(false);
    setSavedInvestigationsMax(null);
    setSavedInvestigationsStatus("loading");
    setSavedInvestigationsError(null);
    setSelectedInvestigationId(null);
    setInvestigationName("");
    setInvestigationDescription("");
    setSavingInvestigation(false);
    setDeletingInvestigationId(null);
    deletingInvestigationRef.current = null;
    setShowViewsDialog(false);
    setSelectedAccessEvidence(readInitialAccessEvidence());
    setError(null);
    setProjectRoleStatus("loading");
    apiFetch(`/projects/${projectId}/my-role`, { signal: controller.signal })
      .then((data) => {
        if (cancelled || !currentProject(projectId, securityGeneration)) return;
        setProjectRole((data?.role as string) || null);
        setRoleGeneration(securityGeneration);
        setProjectRoleStatus("ready");
      })
      .catch((err) => {
        if (cancelled || !currentProject(projectId, securityGeneration)) return;
        setProjectRole(null);
        setProjectRoleStatus("error");
        if (inventoryRequestDenied(err)) listing.withdraw(err instanceof Error ? err.message : "Project access was denied.");
        if (!isAbortError(err)) {
        setError(
            `Project access could not be confirmed; import and saved-view changes remain disabled. ${err instanceof Error ? err.message : "Retry when the API is available."}`,
          );
        }
      });

    apiFetch(`/projects/${projectId}`, { signal: controller.signal })
      .then((data) => {
        if (!cancelled && currentProject(projectId, securityGeneration)) setProject(data as Project);
      })
      .catch((err) => {
        if (!cancelled && currentProject(projectId, securityGeneration)) {
          withdrawProjectAccess(err, projectId, securityGeneration, true);
          setError(err instanceof Error ? err.message : "Project context could not be loaded.");
        }
      });

    apiFetch(`/projects/${projectId}/runs?limit=200`, { signal: controller.signal })
      .then((data) => {
        if (!cancelled && currentProject(projectId, securityGeneration)) {
          setRuns((data?.items || []) as RunOption[]);
          setRunCatalogLimited(!!data?.next_cursor);
          setRunsLoaded(true);
        }
      })
      .catch((err) => {
        if (!cancelled && currentProject(projectId, securityGeneration)) {
          withdrawProjectAccess(err, projectId, securityGeneration);
          setError(err instanceof Error ? err.message : "Project context could not be loaded.");
        }
      });

    apiFetch(`/projects/${projectId}/inventory/stats`, { signal: controller.signal })
      .then((data) => {
        if (!cancelled && currentProject(projectId, securityGeneration)) setInventoryStats((data || null) as InventoryStats | null);
      })
      .catch((err) => {
        if (!cancelled && currentProject(projectId, securityGeneration)) {
          withdrawProjectAccess(err, projectId, securityGeneration);
          setError(err instanceof Error ? err.message : "Failed to load inventory coverage status.");
        }
      });

    refreshSavedInvestigations(undefined, controller.signal).catch(() => {
      // The dialog owns a retryable, non-destructive error state for this request.
    });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [projectContextNonce, projectId, securityGeneration, sessionReady, listing.denied]);

  useEffect(() => {
    if (!runsLoaded) return;
    const knownIneligibleIds = new Set(
      runs.filter((run) => run.status !== "COMPLETE" && run.status !== "INGESTING").map((run) => run.id),
    );
    const selectedKnownIneligible = selectedRunIds.filter((id) => knownIneligibleIds.has(id));
    if (selectedKnownIneligible.length === 0) return;
    setSelectedRunIds((current) => current.filter((id) => !knownIneligibleIds.has(id)));
    setRunScopeWarning(
      `${selectedKnownIneligible.length} selected run${selectedKnownIneligible.length === 1 ? " was" : "s were"} removed because pending, uploaded, or failed runs do not have queryable inventory.`,
    );
  }, [runs, runsLoaded, selectedRunIds]);

  const contextBoundary = JSON.stringify([projectId, securityGeneration, sessionReady]);
  const contextBoundaryRef = useRef(contextBoundary);
  const contextDeniedRef = useRef(false);
  useLayoutEffect(() => {
    const changed = contextBoundaryRef.current !== contextBoundary || (listing.denied && !contextDeniedRef.current);
    contextBoundaryRef.current = contextBoundary;
    contextDeniedRef.current = listing.denied;
    if (!changed) return;
    if (exportResetTimer.current) window.clearTimeout(exportResetTimer.current);
    exportResetTimer.current = null;
    setExportingTab(null);
    setRoleGeneration(null);
    setProjectRole(null);
    setProjectRoleStatus(sessionReady && !listing.denied ? "loading" : "error");
    setProject(null);
    setRuns([]);
    setRunsLoaded(false);
    setRunCatalogLimited(false);
    setRunScopeWarning(null);
    setInventoryStats(null);
    setSavedInvestigations([]);
    setSavedInvestigationsTruncated(false);
    setSavedInvestigationsMax(null);
    setSavedInvestigationsError(null);
    setSavedInvestigationsStatus("loading");
    setSelectedInvestigationId(null);
    setInvestigationName("");
    setInvestigationDescription("");
    setSavingInvestigation(false);
    setDeletingInvestigationId(null);
    deletingInvestigationRef.current = null;
    setShowViewsDialog(false);
    setSelectedSharePointAssessment(null);
    setSelectedAccessEvidence(null);
    setError(null);
  }, [contextBoundary, listing.denied, sessionReady]);

  function currentProject(id: string | undefined, generation: number): boolean {
    return projectIdRef.current === id && securityGenerationRef.current === generation && listing.isAdmitted();
  }

  function withdrawProjectAccess(error: unknown, id: string | undefined, generation: number, projectLookup = false) {
    // Only the canonical project lookup's404 proves this project is missing.
    // A saved-view mutation404 instead refers to an individual deleted view.
    const missingProject = projectLookup && error && typeof error === "object" && "status" in error && error.status === 404;
    if (currentProject(id, generation) && (inventoryRequestDenied(error) || missingProject)) {
      listing.withdraw(error instanceof Error ? error.message : "Project access was denied.");
    }
  }

  function retryInventory() {
    if (listing.denied) setProjectContextNonce((current) => current + 1);
    setRefreshNonce((current) => current + 1);
  }

  const activeTabCopy = INVENTORY_TAB_COPY[activeTab];
  const guidedFilterCount = queryModeActive
    ? QUERYABLE_FIELDS.filter((field) => !!queryFilterReflections[field].summary).length + (includeDeletedApplies ? 1 : 0)
    : [query, endpointFilter, shareFilter, pathPrefix, extFilter, resourceAccess, providerFilter, resourceTypeFilter, itemTypeFilter, exposureFilter].filter((value) => value.trim()).length + (includeDeletedApplies ? 1 : 0);
  const currentPage = cursorHistory.length + 1;
  const pageMarkers = paginationMarkers(currentPage, !!nextCursor);

  return (
    <section className="inventory-workspace">
      <header className="inventory-page-header">
        <div className="inventory-heading-copy">
          <nav aria-label="Breadcrumb" className="inventory-breadcrumb">
            <Link to="/projects">Projects</Link>
            <span aria-hidden="true">/</span>
            <span>{project?.name || projectId || "Project"}</span>
            <span aria-hidden="true">/</span>
            <span>Inventory</span>
          </nav>
          <h1>{project?.name || "Project inventory"}</h1>
          <p>Compare files, folders, shares, libraries, sites, and hosts without losing source or assessment context.</p>
        </div>
        <div className="inventory-header-actions">
          {projectId && canImport ? (
            <Link className="inventory-button-primary" to={`/projects/${projectId}/import`}>
              Import scan
            </Link>
          ) : null}
          {projectId && projectRoleStatus === "loading" ? <span className="inventory-muted-status">Checking import access…</span> : null}
        </div>
      </header>

      {pageError ? (
        <StatusBanner tone="error" title="Some project context could not be loaded">
          <p>{pageError}</p>
          <p className="mt-1">The result table may still be usable, but project scope, run choices, saved views, or permissions may be incomplete.</p>
          <button
            className="mt-2 rounded-md border border-current px-3 py-2 text-xs font-semibold"
            onClick={() => {
              setError(null);
              setProjectContextNonce((current) => current + 1);
            }}
            type="button"
          >
            Retry project context
          </button>
        </StatusBanner>
      ) : null}
      {partialRunCount > 0 ? (
        <StatusBanner tone="warning" title="Inventory is still changing">
          <p>
            {partialRunCount} run{partialRunCount === 1 ? " is" : "s are"} still ingesting. Results include committed records and may be incomplete until ingestion finishes.
          </p>
        </StatusBanner>
      ) : null}
      {incompleteCollectionRunCount > 0 ? (
        <StatusBanner tone="warning" title="Some collection coverage is incomplete">
          <p>
            {incompleteCollectionRunCount} run{incompleteCollectionRunCount === 1 ? " reports" : "s report"} partial, truncated, or failed source discovery. Results remain queryable, but absence from this view is not evidence that an object does not exist.
          </p>
        </StatusBanner>
      ) : null}
      {mixedSharePointPerspectives ? (
        <StatusBanner tone="warning" title="Mixed SharePoint assessment perspectives">
          <p>
            This scope combines application tenant inventory with delegated user-visible results. Treat it as a union of observations, not as one authoritative visibility or exposure statement. Select individual runs to compare perspectives safely.
          </p>
        </StatusBanner>
      ) : delegatedIdentities.length > 0 ? (
        <StatusBanner tone="info" title="Delegated SharePoint visibility scope">
          <p>
            Results include resources visible to {delegatedIdentities.slice(0, 3).join(", ")}
            {delegatedIdentities.length > 3 ? ` and ${delegatedIdentities.length - 3} more assessed identities` : ""}. User-visible does not mean public, broad internal, external, or anonymous.
          </p>
        </StatusBanner>
      ) : null}
      {runScopeWarning ? (
        <StatusBanner tone="warning" title="Run scope was limited">
          <p>{runScopeWarning}</p>
        </StatusBanner>
      ) : null}
      {runCatalogLimited ? (
        <StatusBanner tone="info" title="Run selector shows recent history">
          <p>
            The selector is bounded to the 200 most recent runs. Leave every run unchecked to query all eligible runs, including older history.
          </p>
        </StatusBanner>
      ) : null}
      {preferenceWarning ? (
        <StatusBanner tone="warning" title="Display preferences are not persistent">
          <p>{preferenceWarning}</p>
        </StatusBanner>
      ) : null}

      <div className="inventory-console">
        <div className="inventory-console-topline">
          <div aria-label="Inventory object type" className="inventory-tabs" role="group">
            {(["items", "resources", "endpoints"] as Tab[]).map((tab) => (
              <button
                aria-pressed={activeTab === tab}
                className={activeTab === tab ? "is-active" : ""}
                key={tab}
                onClick={() => setActiveTab(tab)}
                type="button"
              >
                {INVENTORY_TAB_COPY[tab].label}
              </button>
            ))}
          </div>
          <div className="inventory-result-meta" aria-live="polite">
            <strong>{inventoryLoading && !lastLoadedAt ? "Loading" : `${activeResultCount.toLocaleString()} shown`}</strong>
            <span>{nextCursor ? "More available" : `Page ${currentPage}`}</span>
            {lastLoadedAt ? <span title={lastLoadedAt.toLocaleString()}>Updated {lastLoadedAt.toLocaleTimeString()}</span> : null}
          </div>
        </div>

        <div className="inventory-commandbar">
          <label className="inventory-search">
            <span className="sr-only">Search {activeTabCopy.label.toLowerCase()}</span>
            <span aria-hidden="true" className="inventory-search-icon">⌕</span>
            <input
              autoComplete="off"
              onChange={(event) => handleSimpleFilterChange(setQuery, event.target.value)}
              placeholder={activeTab === "items" ? "Search file, path, library, share, site, or host" : activeTab === "resources" ? "Search library, share, site, host, or remark" : "Search site, hostname, address, domain, or key"}
              ref={searchInputRef}
              type="search"
              value={query}
            />
            {query ? (
              <button aria-label="Clear search" onClick={() => handleSimpleFilterChange(setQuery, "")} type="button">
                ×
              </button>
            ) : (
              <kbd>/</kbd>
            )}
          </label>

          <button
            aria-expanded={showGuidedFilters}
            className={`inventory-toolbar-button ${showGuidedFilters ? "is-active" : ""}`}
            onClick={() => setShowGuidedFilters((current) => !current)}
            type="button"
          >
            Filters {guidedFilterCount > 0 ? <span className="inventory-toolbar-count">{guidedFilterCount}</span> : null}
          </button>

          <details className="inventory-popover">
            <summary className="inventory-toolbar-button">
              Runs {activeRunCount > 0 ? <span className="inventory-toolbar-count">{activeRunCount}</span> : null}
            </summary>
            <div className="inventory-popover-panel inventory-run-panel">
              <div className="inventory-popover-heading">
                <div>
                  <p className="inventory-popover-title">Run scope</p>
                  <p className="inventory-popover-copy">
                    The selector shows up to 200 recent runs. No selection queries every eligible run, including older history. Explicit scopes support up to {MAX_EXPLICIT_RUN_SELECTIONS} runs ({activeRunCount} selected).
                  </p>
                </div>
                <button className="inventory-text-button" disabled={activeRunCount === 0} onClick={() => setSelectedRunIds([])} type="button">
                  Clear
                </button>
              </div>
              <div className="inventory-run-list">
                {eligibleRuns.length === 0 ? <p className="inventory-empty-copy">No completed or ingesting runs are present in the recent catalog.</p> : null}
                {unavailableRunCount > 0 ? <p className="inventory-run-note">{unavailableRunCount} pending, uploaded, or failed run{unavailableRunCount === 1 ? " is" : "s are"} excluded because they have no queryable inventory.</p> : null}
                {selectedRunsOutsideCatalog.length > 0 ? (
                  <p className="inventory-run-note">
                    {selectedRunsOutsideCatalog.length} selected run{selectedRunsOutsideCatalog.length === 1 ? " is" : "s are"} outside the recent catalog. The explicit ID scope is preserved; uncheck below to remove it.
                  </p>
                ) : null}
                {selectedRunsOutsideCatalog.map((selectedRunId) => (
                  <label className="inventory-run-option" key={`older:${selectedRunId}`}>
                    <input
                      checked
                      onChange={() => {
                        setSelectedRunIds((current) => current.filter((id) => id !== selectedRunId));
                        setRunScopeWarning(null);
                      }}
                      type="checkbox"
                    />
                    <span>
                      <strong>Selected run outside recent history</strong>
                      <small>{selectedRunId}</small>
                    </span>
                  </label>
                ))}
                {eligibleRuns.map((run) => (
                  <label className="inventory-run-option" key={run.id}>
                    <input
                      checked={selectedRunIds.includes(run.id)}
                      disabled={!selectedRunIds.includes(run.id) && activeRunCount >= MAX_EXPLICIT_RUN_SELECTIONS}
                      onChange={(event) =>
                        setSelectedRunIds((current) => {
                          if (!event.target.checked) {
                            setRunScopeWarning(null);
                            return current.filter((id) => id !== run.id);
                          }
                          if (current.includes(run.id)) return current;
                          if (current.length >= MAX_EXPLICIT_RUN_SELECTIONS) {
                            setRunScopeWarning(
                              `Explicit run scope is limited to ${MAX_EXPLICIT_RUN_SELECTIONS} runs. Clear the selection to query every eligible run, or remove one before adding another.`,
                            );
                            return current;
                          }
                          setRunScopeWarning(null);
                          return [...current, run.id];
                        })
                      }
                      type="checkbox"
                    />
                    <span>
                      <strong>{run.name}</strong>
                      <small>{run.status.replaceAll("_", " ")} · {new Date(run.created_at).toLocaleString()}</small>
                      {run.collection_context && Object.keys(run.collection_context).length > 0 ? (
                        <small>
                          {providerLabel(collectionContextProvider(run.collection_context))} · {collectionModeLabel(run.collection_context.collection_mode)}
                          {assessedIdentity(run.collection_context) ? ` · ${assessedIdentity(run.collection_context)}` : ""}
                          {collectionLimitationLabel(run.collection_context) ? ` · ${collectionLimitationLabel(run.collection_context)}` : ""}
                        </small>
                      ) : null}
                    </span>
                  </label>
                ))}
              </div>
            </div>
          </details>

          <button className="inventory-toolbar-button" onClick={() => setShowViewsDialog(true)} type="button">
            Saved views {savedInvestigations.length > 0 ? <span className="inventory-toolbar-count">{savedInvestigations.length}</span> : null}
          </button>

          <button
            className="inventory-toolbar-button"
            disabled={inventoryLoading || exportingTab !== null || listing.denied || !sessionReady}
            onClick={exportInventoryCsv}
            title={`Stream all filtered ${activeTabCopy.label.toLowerCase()} as CSV`}
            type="button"
          >
            {exportingTab ? "Starting export…" : "Export CSV"}
          </button>

          {activeTab === "items" ? (
            <ColumnPicker options={ITEM_COLUMN_OPTIONS} selected={itemColumns} onToggle={toggleItemColumn} onMove={moveItemColumn} onReset={() => setItemColumns(DEFAULT_ITEM_COLUMNS)} />
          ) : null}
          {activeTab === "resources" ? (
            <ColumnPicker options={RESOURCE_COLUMN_OPTIONS} selected={resourceColumns} onToggle={toggleResourceColumn} onMove={moveResourceColumn} onReset={() => setResourceColumns(DEFAULT_RESOURCE_COLUMNS)} />
          ) : null}
          {activeTab === "endpoints" ? (
            <ColumnPicker options={ENDPOINT_COLUMN_OPTIONS} selected={endpointColumns} onToggle={toggleEndpointColumn} onMove={moveEndpointColumn} onReset={() => setEndpointColumns(DEFAULT_ENDPOINT_COLUMNS)} />
          ) : null}

          <button
            aria-label={`${density === "compact" ? "Compact" : "Comfortable"} density; switch to ${density === "compact" ? "comfortable" : "compact"} table density`}
            className="inventory-toolbar-button"
            onClick={() => setDensity((current) => (current === "compact" ? "comfortable" : "compact"))}
            title="Change row density"
            type="button"
          >
            {density === "compact" ? "Compact" : "Comfortable"}
          </button>
          <button
            aria-label="Refresh inventory"
            className="inventory-toolbar-button is-icon"
            disabled={inventoryLoading}
            onClick={retryInventory}
            title="Refresh inventory"
            type="button"
          >
            ↻
          </button>
        </div>

        {hasActiveFilters ? (
          <div className="inventory-active-filters" aria-label="Active filters" role="group">
            <span className="inventory-active-label">Active</span>
            {queryModeActive
              ? QUERYABLE_FIELDS.map((field) =>
                  queryFilterReflections[field].summary ? (
                    <span className="inventory-filter-chip" key={field}>
                      <strong>{QUERY_FIELD_LABELS[field]}</strong> {queryFilterReflections[field].summary}
                      <button aria-label={`Remove ${QUERY_FIELD_LABELS[field]} filter`} onClick={() => removeAppliedQueryField(field)} type="button">
                        ×
                      </button>
                    </span>
                  ) : null,
                )
              : (
                  [
                    ["search", "Search", query],
                    ["endpoint", "Endpoint", endpointFilter],
                    ["share", "Share", shareFilter],
                    ["path", "Path", pathPrefix],
                    ["ext", "Extension", extFilter],
                    ["access", "Compatibility Access", resourceAccess],
                    ["provider", "Source", providerFilter],
                    ["resource_type", "Resource Type", resourceTypeFilter],
                    ["item_type", "Item Type", itemTypeFilter],
                    ["exposure", "Exposure", exposureFilter],
                  ] as Array<[InventoryQueryField, string, string]>
                ).map(([field, label, value]) =>
                  value.trim() ? (
                    <span className="inventory-filter-chip" key={field}>
                      <strong>{label}</strong> {value}
                      <button aria-label={`Remove ${label} filter`} onClick={() => clearFilterField(field)} type="button">
                        ×
                      </button>
                    </span>
                  ) : null,
                )}
            {includeDeletedApplies ? (
              <span className="inventory-filter-chip">
                <strong>Items</strong> Include deleted
                <button aria-label="Exclude deleted items" onClick={() => setIncludeDeleted(false)} type="button">×</button>
              </span>
            ) : null}
            {activeRunCount > 0 ? (
              <span className="inventory-filter-chip">
                <strong>Runs</strong> {activeRunCount} selected
                <button aria-label="Clear run scope" onClick={() => setSelectedRunIds([])} type="button">
                  ×
                </button>
              </span>
            ) : null}
            <button className="inventory-clear-all" onClick={clearAllFilters} type="button">
              Clear all
            </button>
          </div>
        ) : (
          <p className="inventory-command-hint">Tip: focus search with <kbd>/</kbd>. Hover a table value to filter, exclude, or copy it.</p>
        )}

        {showGuidedFilters ? (
          <section aria-label="Guided filters" className="inventory-filter-panel">
            <div className="inventory-filter-panel-heading">
              <div>
                <h2>Filters</h2>
                <p>These apply to the complete server-side result set, not only this page.</p>
              </div>
              <div className="inventory-inline-actions">
                <button onClick={() => setShowAdvancedQuery((current) => !current)} type="button">
                  {showAdvancedQuery ? "Hide query" : "Advanced query"}
                </button>
                <button disabled={!hasGuidedFilters && !queryModeActive} onClick={clearFieldFilters} type="button">
                  Clear filters
                </button>
              </div>
            </div>

            <div className="inventory-filter-grid">
              <label className={FILTER_LABEL_CLASS}>
                Site or endpoint
                <input className={FILTER_INPUT_CLASS} onChange={(event) => handleSimpleFilterChange(setEndpointFilter, event.target.value)} placeholder="Site, hostname, key, or address" value={endpointFilter} />
              </label>
              <label className={FILTER_LABEL_CLASS}>
                Source
                <select className={FILTER_SELECT_CLASS} onChange={(event) => handleSimpleFilterChange(setProviderFilter, event.target.value)} value={providerFilter}>
                  <option value="">All sources</option>
                  <option value="sharepoint">SharePoint</option>
                  <option value="smb">SMB</option>
                  <option value="nfs">NFS</option>
                </select>
              </label>
              {activeTab !== "endpoints" ? (
                <label className={FILTER_LABEL_CLASS}>
                  Share or library
                  <input className={FILTER_INPUT_CLASS} onChange={(event) => handleSimpleFilterChange(setShareFilter, event.target.value)} placeholder="Finance documents" value={shareFilter} />
                </label>
              ) : null}
              <label className={FILTER_LABEL_CLASS}>
                Resource kind
                <select className={FILTER_SELECT_CLASS} onChange={(event) => handleSimpleFilterChange(setResourceTypeFilter, event.target.value)} value={resourceTypeFilter}>
                  <option value="">All resource kinds</option>
                  <option value="sharepoint_library">SharePoint library</option>
                  <option value="smb_share">SMB share</option>
                  <option value="nfs_share">NFS export</option>
                </select>
              </label>
              {activeTab === "items" ? (
                <label className={FILTER_LABEL_CLASS}>
                  Item type
                  <select className={FILTER_SELECT_CLASS} onChange={(event) => handleSimpleFilterChange(setItemTypeFilter, event.target.value)} value={itemTypeFilter}>
                    <option value="">Files and directories</option>
                    <option value="directory">Directories only</option>
                    <option value="file">Files only</option>
                  </select>
                </label>
              ) : null}
              <label className={FILTER_LABEL_CLASS}>
                Exposure
                <select className={FILTER_SELECT_CLASS} onChange={(event) => handleSimpleFilterChange(setExposureFilter, event.target.value)} value={exposureFilter}>
                  <option value="">Any exposure state</option>
                  <option value="ANONYMOUS">Anonymous access</option>
                  <option value="EXTERNAL">External access</option>
                  <option value="BROAD_INTERNAL">Broad internal</option>
                  <option value="USER_VISIBLE">User-visible (not public)</option>
                  <option value="RESTRICTED">Restricted</option>
                  <option value="UNKNOWN">Unknown</option>
                </select>
              </label>
              {activeTab === "items" ? (
                <>
                  <label className={FILTER_LABEL_CLASS}>
                    Path starts with
                    <input className={FILTER_INPUT_CLASS} onChange={(event) => handleSimpleFilterChange(setPathPrefix, event.target.value)} placeholder="/Finance/Quarterly or \\Finance\\Quarterly" value={pathPrefix} />
                  </label>
                  <label className={FILTER_LABEL_CLASS}>
                    Extension
                    <input className={FILTER_INPUT_CLASS} list="inventory-extension-options" onChange={(event) => handleSimpleFilterChange(setExtFilter, event.target.value)} placeholder=".pst" value={extFilter} />
                  </label>
                </>
              ) : null}
              {activeTab === "items" ? (
                <label className={`${FILTER_LABEL_CLASS} flex items-center gap-2 self-end rounded-md border border-slate-300 px-3 py-2 dark:border-slate-700`}>
                  <input checked={includeDeleted} className="accent-emerald-600" onChange={(event) => setIncludeDeleted(event.target.checked)} type="checkbox" />
                  Include deleted records
                </label>
              ) : null}
              {activeTab === "resources" ? (
                <label className={FILTER_LABEL_CLASS} title="Filters the stable compatibility field; inspect Observed Access for richer sampled evidence">
                  Compatibility access
                  <select className={FILTER_SELECT_CLASS} onChange={(event) => handleSimpleFilterChange(setResourceAccess, event.target.value)} value={resourceAccess}>
                    <option value="">Any access</option>
                    <option value="readable">Read observed</option>
                    <option value="list_only">List observed</option>
                    <option value="no_access">Access denied</option>
                    <option value="unknown">Other / no read-list classification</option>
                  </select>
                </label>
              ) : null}
            </div>

            {activeTab === "items" && extensions.length > 0 ? (
              <div className="inventory-facet-row" aria-label="Common extensions" role="group">
                <span title={extensionCountsLowerBound ? "Counts are confirmed lower bounds while ingestion or aggregate repair is incomplete." : undefined}>
                  Common{extensionCountsLowerBound ? " (at least)" : ""}
                </span>
                {extensions.slice(0, 8).map((facet) => (
                  <button className={extFilter === facet.ext ? "is-active" : ""} key={facet.ext} onClick={() => handleSimpleFilterChange(setExtFilter, extFilter === facet.ext ? "" : facet.ext)} type="button">
                    {facet.ext} <small>{extensionCountsLowerBound ? "≥" : ""}{facet.count.toLocaleString()}</small>
                  </button>
                ))}
              </div>
            ) : null}
            {activeTab === "items" && extensionCountsLowerBound && extensions.length === 0 ? (
              <p className="inventory-query-error" role="status">
                Extension facets are unavailable for this broad run scope. Narrow the run selection or apply retention; an empty facet is not evidence that no files exist.
              </p>
            ) : null}
          </section>
        ) : null}

        {showAdvancedQuery ? (
          <section aria-label="Advanced inventory query" className="inventory-query-panel">
            <div className="inventory-query-main">
              <label htmlFor="inventory-query">Advanced query</label>
              <textarea
                aria-describedby="inventory-query-help"
                id="inventory-query"
                onChange={(event) => setInventoryQueryInput(event.target.value)}
                placeholder={'provider = "sharepoint" AND exposure = "ANONYMOUS"'}
                value={inventoryQueryInput}
              />
              <p id="inventory-query-help">Fields: search, endpoint, share, path, ext, access, provider, source, resource_type, item_type, file_archive_status, exposure. Operators: = exact, ~ contains, ^ starts with, AND, OR, ! not. Double a quote mark inside a quoted value.</p>
            </div>
            <div className="inventory-query-actions">
              <button className="inventory-button-primary" onClick={handleInventoryQueryApply} type="button">Apply query</button>
              <button className="inventory-button-secondary" onClick={() => setInventoryQueryInput('provider = "sharepoint" AND exposure = "ANONYMOUS"')} type="button">Example</button>
              <button className="inventory-button-secondary" onClick={() => { setInventoryQueryInput(""); clearSimpleFilters(); clearAppliedInventoryQuery(); }} type="button">Clear</button>
            </div>
            {queryError ? <p className="inventory-query-error" role="alert">{queryError}</p> : null}
          </section>
        ) : null}
      </div>

      <section aria-busy={inventoryLoading} aria-labelledby="inventory-results-title" className="inventory-results" id="inventory-results">
        <div className="inventory-results-header">
          <div>
            <h2 id="inventory-results-title">{activeTabCopy.label}</h2>
            <p>{activeTabCopy.description}</p>
          </div>
          <span>{activeColumnCount} columns · server order · CSV exports the filtered scope</span>
        </div>

        {inventoryError ? (
          <div className="inventory-inline-error" role="alert">
            <div>
              <strong>Inventory could not be loaded</strong>
              <p>{inventoryError}</p>
            </div>
            <button onClick={retryInventory} type="button">Retry</button>
          </div>
        ) : null}

        {inventoryLoading && activeResultCount === 0 ? (
          <div aria-label="Loading inventory" className="inventory-skeleton" role="status">
            {Array.from({ length: 8 }, (_, index) => <span key={index} />)}
          </div>
        ) : null}

        {!inventoryLoading && !inventoryError && activeResultCount === 0 ? (
          <StatePanel
            actions={hasActiveFilters ? <button className="inventory-button-secondary" onClick={clearAllFilters} type="button">Clear filters</button> : projectId && canImport ? <Link className="inventory-button-primary" to={`/projects/${projectId}/import`}>Import a scan</Link> : null}
            description={hasActiveFilters ? activeTabCopy.emptyBody : "No collected records are available in this project yet."}
            title={hasActiveFilters ? activeTabCopy.emptyTitle : "No inventory data"}
          />
        ) : null}

        {activeResultCount > 0 ? (
          <div className={`inventory-table-scroll is-${density}`} ref={tableScrollRef}>
            {inventoryLoading ? <div className="inventory-loading-strip" role="status">Refreshing results…</div> : null}
            {activeTab === "items" ? <InventoryTable tab="items" rows={items} columns={itemColumns} onToggleColumn={toggleItemColumn} runs={runs} selectedAccessEvidence={selectedAccessEvidence} onFilter={applyCellFilter} onCopy={copyExactValue} onAssessment={setSelectedSharePointAssessment} onResourceItems={viewCollectedResourceItems} onAccessEvidence={setSelectedAccessEvidence} /> : null}
            {activeTab === "resources" ? <InventoryTable tab="resources" rows={resources} columns={resourceColumns} onToggleColumn={toggleResourceColumn} runs={runs} selectedAccessEvidence={selectedAccessEvidence} onFilter={applyCellFilter} onCopy={copyExactValue} onAssessment={setSelectedSharePointAssessment} onResourceItems={viewCollectedResourceItems} onAccessEvidence={setSelectedAccessEvidence} /> : null}
            {activeTab === "endpoints" ? <InventoryTable tab="endpoints" rows={endpoints} columns={endpointColumns} onToggleColumn={toggleEndpointColumn} runs={runs} selectedAccessEvidence={selectedAccessEvidence} onFilter={applyCellFilter} onCopy={copyExactValue} onAssessment={setSelectedSharePointAssessment} onResourceItems={viewCollectedResourceItems} onAccessEvidence={setSelectedAccessEvidence} /> : null}
          </div>
        ) : null}

        {paginationNotice ? (
          <div className="inventory-inline-error" role="status">
            <p>{paginationNotice}</p>
            <button onClick={() => moveToPage(1)} type="button">Return to first page</button>
          </div>
        ) : null}
        <footer className="inventory-pagination">
          <span>Page {currentPage} · up to 200 rows per page · numbers show known pages</span>
          <nav aria-label="Inventory pages" className="inventory-page-controls">
            <button aria-label="Go to previous page" disabled={cursorHistory.length === 0 || inventoryLoading} onClick={movePrev} type="button">Previous</button>
            <span className="inventory-page-numbers">
              {pageMarkers.map((marker, index) =>
                marker === "ellipsis" ? (
                  <span aria-hidden="true" className="inventory-page-ellipsis" key={`ellipsis-${index}`}>…</span>
                ) : (
                  <button
                    aria-current={marker === currentPage ? "page" : undefined}
                    aria-label={marker === currentPage ? `Page ${marker}, current page` : `Go to page ${marker}`}
                    className={marker === currentPage ? "is-current" : ""}
                    disabled={inventoryLoading || marker === currentPage}
                    key={marker}
                    onClick={() => moveToPage(marker)}
                    type="button"
                  >
                    {marker}
                  </button>
                ),
              )}
            </span>
            <button aria-label="Go to next page" disabled={!nextCursor || inventoryLoading} onClick={moveNext} type="button">Next</button>
          </nav>
        </footer>
      </section>

      <Dialog
        description={selectedSharePointAssessment
          ? `Evidence captured by ${selectedSharePointAssessment.runName}. Status describes the collection-time observation, not a live browser check.`
          : undefined}
        footer={selectedSharePointAssessment ? (
          <>
            {selectedSharePointAssessment.canonicalUrl ? (
              <a className="inventory-button-secondary" href={selectedSharePointAssessment.canonicalUrl} rel="noreferrer" target="_blank">
                Open SharePoint <span aria-hidden="true">↗</span>
              </a>
            ) : null}
            {selectedSharePointAssessment.resource && selectedSharePointAssessment.assessment.canViewItems ? (
              <button className="inventory-button-primary" onClick={() => viewCollectedResourceItems(selectedSharePointAssessment.resource as InventoryResource)} type="button">
                View collected files &amp; folders
              </button>
            ) : null}
            <button className="inventory-button-secondary" onClick={() => setSelectedSharePointAssessment(null)} type="button">
              Close
            </button>
          </>
        ) : null}
        onClose={() => setSelectedSharePointAssessment(null)}
        open={selectedSharePointAssessment !== null}
        size="lg"
        title={selectedSharePointAssessment ? `${selectedSharePointAssessment.title} assessment` : "SharePoint assessment"}
      >
        {selectedSharePointAssessment ? (
          <div className="inventory-assessment-dialog">
            <div className="inventory-assessment-dialog-statuses">
              <span className={`inventory-assessment-badge is-${selectedSharePointAssessment.assessment.availability.tone}`}>
                {selectedSharePointAssessment.assessment.availability.label}
              </span>
              <span className={`inventory-assessment-badge is-${selectedSharePointAssessment.assessment.lifecycle.tone}`}>
                {selectedSharePointAssessment.assessment.lifecycle.label}
              </span>
              {selectedSharePointAssessment.assessment.content ? (
                <span className={`inventory-assessment-badge is-${selectedSharePointAssessment.assessment.content.tone}`}>
                  {selectedSharePointAssessment.assessment.content.label}
                </span>
              ) : null}
            </div>
            <dl className="inventory-assessment-detail-grid">
              {selectedSharePointAssessment.assessment.details.map((detail) => (
                <div key={`${detail.label}-${detail.value}`}>
                  <dt>{detail.label}</dt>
                  <dd title={detail.value}>{detail.value}</dd>
                </div>
              ))}
            </dl>
            {selectedSharePointAssessment.assessment.evidence ? (
              <section className="inventory-assessment-evidence" aria-label="Provider evidence">
                <h3>Provider evidence</h3>
                <p>{selectedSharePointAssessment.assessment.evidence}</p>
              </section>
            ) : null}
            <p className="inventory-assessment-caveat">
              “Not found or not visible” is kept separate from “inaccessible” and “unknown.” Empty is shown only when the collector explicitly recorded a complete enumeration and an empty content state.
            </p>
          </div>
        ) : null}
      </Dialog>

      {projectId && selectedAccessEvidence ? (
        <AccessEvidencePanel
          onClose={() => setSelectedAccessEvidence(null)}
          projectId={projectId}
          resourceId={selectedAccessEvidence.resourceId}
          resourceName={selectedAccessEvidence.resourceName}
          runId={selectedAccessEvidence.runId}
        />
      ) : null}

      <Dialog
        description={
          savedInvestigationsStatus === "error"
            ? "The current shared-view list is unavailable. Existing inventory remains usable, but changes stay disabled until the list is reloaded."
            : savedInvestigationsStatus === "loading"
              ? "Loading the authoritative team-view list. Changes remain disabled until it succeeds."
            : canManageSavedInvestigations
            ? "Open a team view or save the current tab, run scope, and filters."
            : "Open a team view. Saving, updating, and deleting shared views requires project operator access."
        }
        onClose={() => setShowViewsDialog(false)}
        open={showViewsDialog}
        size="lg"
        title="Saved inventory views"
      >
        <div className="inventory-saved-layout">
          <section className="inventory-saved-list" aria-label="Saved views">
            <div className="inventory-dialog-section-heading">
              <h3>Team views</h3>
              <span>{savedInvestigationsStatus === "loading" ? "…" : savedInvestigations.length}</span>
            </div>
            {savedInvestigationsStatus === "loading" ? (
              <p className="inventory-empty-copy" role="status">Loading the authoritative shared-view list…</p>
            ) : null}
            {savedInvestigationsStatus === "error" ? (
              <div className="inventory-empty-copy" role="alert">
                <h3>Shared views unavailable</h3>
                <p>{savedInvestigationsError || "The shared-view list could not be loaded."} No saved-view changes will be sent until a successful reload.</p>
                <button
                  className="inventory-text-button"
                  onClick={() => { refreshSavedInvestigations().catch(() => undefined); }}
                  type="button"
                >
                  Retry shared views
                </button>
              </div>
            ) : null}
            {savedInvestigationsStatus === "ready" && savedInvestigationsTruncated ? (
              <p className="inventory-empty-copy" role="status">
                Showing the {savedInvestigationsMax ?? savedInvestigations.length} most recently updated views. {canManageSavedInvestigations ? "Delete unused views to reveal older entries." : "Ask a project operator to remove unused views if older entries are needed."}
              </p>
            ) : null}
            {savedInvestigationsStatus === "ready" && savedInvestigations.length === 0 ? <p className="inventory-empty-copy">No saved views yet.</p> : null}
            {savedInvestigations.map((investigation) => (
              <article className={investigation.id === selectedInvestigationId ? "is-selected" : ""} key={investigation.id}>
                <div>
                  <strong>{investigation.name}</strong>
                  <small>{INVENTORY_TAB_COPY[investigation.target_tab].label} · Updated {new Date(investigation.updated_at).toLocaleString()}</small>
                  {investigation.description ? <p>{investigation.description}</p> : null}
                  {investigation.query_text ? <code>{investigation.query_text}</code> : null}
                  {investigation.definition_available === false ? (
                    <p role="status">Definition unavailable: this legacy view exceeds current safety limits or is invalid. Delete it and save a replacement.</p>
                  ) : null}
                </div>
                <div className="inventory-inline-actions">
                  <button
                    disabled={investigation.definition_available === false}
                    onClick={() => { applySavedInvestigation(investigation); setShowViewsDialog(false); }}
                    title={investigation.definition_available === false ? "This legacy definition cannot be loaded safely." : undefined}
                    type="button"
                  >
                    Open
                  </button>
                  {canManageSavedInvestigations ? (
                    <button className="is-danger" disabled={deletingInvestigationId !== null} onClick={() => deleteInvestigation(investigation)} type="button">{deletingInvestigationId === investigation.id ? "Deleting…" : "Delete"}</button>
                  ) : null}
                </div>
              </article>
            ))}
          </section>
          <section className="inventory-save-form" aria-label={canManageSavedInvestigations ? "Save current view" : "Saved view permissions"}>
            {canManageSavedInvestigations ? (
              <>
                <div className="inventory-dialog-section-heading">
                  <h3>{selectedInvestigationId ? "Update view" : "Save current view"}</h3>
                  {selectedInvestigationId ? <button className="inventory-text-button" onClick={() => { setSelectedInvestigationId(null); setInvestigationName(""); setInvestigationDescription(""); }} type="button">Save as new</button> : null}
                </div>
                <label className={FILTER_LABEL_CLASS}>Name<input className={FILTER_INPUT_CLASS} onChange={(event) => setInvestigationName(event.target.value)} placeholder="Readable finance exposure" value={investigationName} /></label>
                <label className={FILTER_LABEL_CLASS}>Notes<textarea className={`${FILTER_INPUT_CLASS} min-h-[88px]`} onChange={(event) => setInvestigationDescription(event.target.value)} placeholder="Purpose or handoff notes" value={investigationDescription} /></label>
                <div className="inventory-view-summary"><strong>Current scope</strong><code>{currentInvestigationSummary() || "All records"}</code><span>{activeTabCopy.label} · {activeRunCount === 0 ? "all runs" : `${activeRunCount} runs`}</span></div>
                <div className="inventory-inline-actions">
                  <button
                    className="inventory-button-primary"
                    disabled={
                      savingInvestigation ||
                      (!selectedInvestigationId && savedInvestigationCreateBlocked)
                    }
                    onClick={selectedInvestigationId ? updateInvestigation : saveInvestigation}
                    title={
                      !selectedInvestigationId && savedInvestigationCreateBlocked
                        ? `This project has reached its ${savedInvestigationsMax ?? "configured"}-view limit. Delete unused views first.`
                        : undefined
                    }
                    type="button"
                  >
                    {savingInvestigation
                      ? "Saving…"
                      : selectedInvestigationId
                        ? "Update view"
                        : savedInvestigationCreateBlocked
                          ? "View limit reached"
                          : "Save view"}
                  </button>
                </div>
              </>
            ) : hasSavedInvestigationWriteRole ? (
              <div className="inventory-empty-copy" role="status">
                <h3>Changes temporarily disabled</h3>
                <p>
                  {savedInvestigationsStatus === "loading"
                    ? "Loading the authoritative shared-view list. Save, update, and delete become available when it succeeds."
                    : "Reload the shared-view list before changing it. This prevents overwriting or exceeding a list whose current state is unknown."}
                </p>
              </div>
            ) : (
              <div className="inventory-empty-copy" role="status">
                <h3>Read-only team views</h3>
                <p>
                  {projectRoleStatus === "loading"
                    ? "Checking project permissions. Shared-view changes stay disabled until access is confirmed."
                    : projectRoleStatus === "error"
                      ? "Project permissions could not be confirmed. Retry project context before changing shared views."
                      : "You can open and use every team view, but only project operators and administrators can save, update, or delete shared views."}
                </p>
              </div>
            )}
          </section>
        </div>
      </Dialog>

      <datalist id="inventory-extension-options">{extensions.map((facet) => <option key={facet.ext} value={facet.ext}>{facet.count}</option>)}</datalist>
      <div aria-live="polite" className={`inventory-copy-notice ${copiedNotice ? "is-visible" : ""}`} role="status">{copiedNotice}</div>
    </section>
  );
}
