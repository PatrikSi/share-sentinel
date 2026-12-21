import type { InventoryQueryClause, InventoryQueryField, InventoryQueryGroup } from "@/lib/inventory-query";
import type { QueryFilterReflection } from "@/lib/inventory-view";

export const QUERYABLE_FIELDS: InventoryQueryField[] = ["search", "endpoint", "share", "path", "ext", "access", "provider", "source", "resource_type", "item_type", "file_archive_status", "exposure"];
export const ACCESS_QUERY_ALIASES: Record<string, string> = {
  no_access: "no_access",
  none: "no_access",
  denied: "no_access",
  access_denied: "no_access",
  list_only: "list_only",
  list: "list_only",
  browse: "list_only",
  list_observed: "list_only",
  readable: "readable",
  read: "readable",
  read_only: "readable",
  read_observed: "readable",
  read_write: "readable",
  "read-write": "readable",
  unknown: "unknown",
  inconclusive: "unknown",
  not_tested: "unknown",
};
export const EXPOSURE_QUERY_ALIASES: Record<string, string> = {
  user_visible: "USER_VISIBLE",
  uservisible: "USER_VISIBLE",
  broad_internal: "BROAD_INTERNAL",
  broadinternal: "BROAD_INTERNAL",
  external: "EXTERNAL",
  anonymous: "ANONYMOUS",
  anyone: "ANONYMOUS",
  restricted: "RESTRICTED",
  unknown: "UNKNOWN",
};

export function normalizeReflectionValue(field: InventoryQueryField, value: string): string {
  const trimmed = value.trim();
  if (field === "ext") {
    if (!trimmed) return "";
    return trimmed.startsWith(".") ? trimmed.toLowerCase() : `.${trimmed.toLowerCase()}`;
  }
  if (field === "access") {
    return ACCESS_QUERY_ALIASES[trimmed.toLowerCase().replaceAll(" ", "_")] || trimmed.toLowerCase();
  }
  if (field === "provider" || field === "source" || field === "resource_type" || field === "item_type" || field === "file_archive_status") return trimmed.toLowerCase().replaceAll("-", "_").replaceAll(" ", "_");
  if (field === "exposure") {
    const normalized = trimmed.toLowerCase().replaceAll(" ", "_");
    return EXPOSURE_QUERY_ALIASES[normalized] || trimmed.toUpperCase();
  }
  return trimmed;
}

export function formatClauseMode(clause: InventoryQueryClause): string {
  const operatorLabel = clause.operator === "equals" ? "equals" : clause.operator;
  return `${clause.negated ? "NOT " : ""}${operatorLabel}`;
}

export function formatClauseSummary(clause: InventoryQueryClause): string {
  return `${formatClauseMode(clause)} ${normalizeReflectionValue(clause.field, clause.value)}`;
}

export function buildQueryFilterReflection(groups: InventoryQueryGroup[], field: InventoryQueryField): QueryFilterReflection {
  const clauses = [
    ...new Map(
      groups
        .flatMap((group) => group.filter((clause) => clause.field === field))
        .map((clause) => [`${clause.field}:${clause.operator}:${clause.negated}:${normalizeReflectionValue(field, clause.value)}`, clause]),
    ).values(),
  ];
  if (clauses.length === 0) {
    return { value: "", modeLabel: null, summary: null, selectValue: "" };
  }

  const normalizedValues = clauses.map((clause) => normalizeReflectionValue(field, clause.value));
  const modeLabel = clauses.length === 1 ? formatClauseMode(clauses[0]) : `${clauses.length} clauses`;
  const summary = clauses.map((clause) => formatClauseSummary(clause)).join(" OR ");
  const selectValue =
    clauses.length === 1 && !clauses[0].negated && clauses[0].operator === "equals" ? normalizedValues[0] : "";

  return {
    value: clauses.length === 1 ? normalizedValues[0] : normalizedValues.join(" | "),
    modeLabel,
    summary,
    selectValue,
  };
}

export function blankQueryFilterReflections(): Record<InventoryQueryField, QueryFilterReflection> {
  return {
    search: { value: "", modeLabel: null, summary: null, selectValue: "" },
    endpoint: { value: "", modeLabel: null, summary: null, selectValue: "" },
    share: { value: "", modeLabel: null, summary: null, selectValue: "" },
    path: { value: "", modeLabel: null, summary: null, selectValue: "" },
    ext: { value: "", modeLabel: null, summary: null, selectValue: "" },
    access: { value: "", modeLabel: null, summary: null, selectValue: "" },
    provider: { value: "", modeLabel: null, summary: null, selectValue: "" },
    source: { value: "", modeLabel: null, summary: null, selectValue: "" },
    resource_type: { value: "", modeLabel: null, summary: null, selectValue: "" },
    item_type: { value: "", modeLabel: null, summary: null, selectValue: "" },
    file_archive_status: { value: "", modeLabel: null, summary: null, selectValue: "" },
    exposure: { value: "", modeLabel: null, summary: null, selectValue: "" },
  };
}


export function quoteInventoryQueryValue(value: string): string | null {
  const normalized = value.replace(/[\r\n]+/g, " ").trim();
  if (!normalized) return null;
  return `"${normalized.replaceAll('"', '""')}"`;
}

export function serializeInventoryClause(clause: InventoryQueryClause): string | null {
  const value = quoteInventoryQueryValue(clause.value);
  if (!value) return null;
  const operator = clause.operator === "equals" ? "=" : clause.operator === "contains" ? "~" : "^";
  return `${clause.negated ? "!" : ""}${clause.field}${operator}${value}`;
}

export function serializeInventoryGroups(groups: InventoryQueryGroup[]): string | null {
  const serializedGroups: string[] = [];
  for (const group of groups) {
    const serializedClauses = group.map(serializeInventoryClause);
    if (serializedClauses.some((clause) => clause === null)) return null;
    if (serializedClauses.length > 0) serializedGroups.push(serializedClauses.join(" AND "));
  }
  return serializedGroups.join(" OR ");
}


export type InventoryGuidedFilters = {
  query: string;
  endpoint: string;
  share: string;
  path: string;
  ext: string;
  access: string;
  provider: string;
  resourceType: string;
  itemType: string;
  exposure: string;
};

/** Guided controls and the DSL use exactly the same server-side semantics. */
export function inventoryListingDsl(appliedQuery: string, filters: InventoryGuidedFilters): string {
  if (appliedQuery.trim()) return appliedQuery.trim();
  const clauses: InventoryQueryGroup = [];
  const fields: Array<[keyof InventoryGuidedFilters, InventoryQueryField, InventoryQueryClause["operator"]]> = [
    ["query", "search", "contains"], ["endpoint", "endpoint", "contains"],
    ["share", "share", "contains"], ["path", "path", "startswith"],
    ["ext", "ext", "equals"], ["access", "access", "equals"],
    ["provider", "provider", "equals"], ["resourceType", "resource_type", "equals"],
    ["itemType", "item_type", "equals"], ["exposure", "exposure", "equals"],
  ];
  for (const [key, field, operator] of fields) {
    const value = filters[key].trim();
    if (value) clauses.push({ field, operator, value, negated: false });
  }
  return serializeInventoryGroups(clauses.length ? [clauses] : []) || "";
}

export type InventoryListingScope = {
  projectId: string;
  generation: number;
  tab: import("@/lib/inventory-view").Tab;
  dsl: string;
  runIds: string;
  includeDeleted: boolean;
};

/** Cursor and refresh are request state, never part of the filter scope. */
export function inventoryScopeKey(scope: InventoryListingScope): string {
  return JSON.stringify([scope.projectId, scope.generation, scope.tab, scope.dsl, scope.runIds, scope.includeDeleted]);
}

export function inventoryListingPath(scope: InventoryListingScope, cursor: string | null): string {
  const query = new URLSearchParams({ limit: "200" });
  if (cursor) query.set("cursor", cursor);
  if (scope.runIds) query.set("run_ids", scope.runIds);
  if (scope.tab === "items" && scope.includeDeleted) query.set("include_deleted", "true");
  if (scope.dsl) query.set("query_dsl", scope.dsl);
  return `/projects/${scope.projectId}/inventory/${scope.tab}?${query.toString()}`;
}
