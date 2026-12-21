import { describe, expect, it } from "vitest";

import { parseInventoryQuery } from "@/lib/inventory-query";
import { buildQueryFilterReflection, inventoryListingDsl, inventoryListingPath, inventoryScopeKey, serializeInventoryGroups, type InventoryGuidedFilters, type InventoryListingScope } from "@/lib/inventory-view-query";

const filters: InventoryGuidedFilters = { query: "", endpoint: "", share: "", path: "", ext: "", access: "", provider: "", resourceType: "", itemType: "", exposure: "" };
const scope: InventoryListingScope = { projectId: "synthetic-project", generation: 1, tab: "items", dsl: "", runIds: "", includeDeleted: false };

describe("inventory view query contract", () => {
  it("round-trips guided quotes/backslashes/newlines without introducing query operators", () => {
    const value = 'finance "OR" \\archive\nnew';
    const serialized = inventoryListingDsl("", { ...filters, query: value, path: "/sensitive folder/", provider: "sharepoint", exposure: "ANONYMOUS" });
    expect(parseInventoryQuery(serialized)).toEqual([[{ field: "search", operator: "contains", value: 'finance "OR" \\archive new', negated: false }, { field: "path", operator: "startswith", value: "/sensitive folder/", negated: false }, { field: "provider", operator: "equals", value: "sharepoint", negated: false }, { field: "exposure", operator: "equals", value: "ANONYMOUS", negated: false }]]);
  });

  it("keeps applied DSL authoritative until the guided editor explicitly replaces it", () => {
    expect(inventoryListingDsl('  !ext=".pst" OR provider="sharepoint"  ', { ...filters, query: "not-applied" })).toBe('!ext=".pst" OR provider="sharepoint"');
  });

  it("retains OR/AND/negation and reflection aliases in saved query serialization", () => {
    const groups = parseInventoryQuery('access="read-write" AND ext="PST" OR !provider="smb"');
    const serialized = serializeInventoryGroups(groups)!;
    expect(parseInventoryQuery(serialized)).toEqual(groups);
    expect(buildQueryFilterReflection(groups, "access")).toMatchObject({ value: "readable", selectValue: "readable", modeLabel: "equals" });
    expect(buildQueryFilterReflection(groups, "ext").value).toBe(".pst");
    expect(buildQueryFilterReflection(groups, "provider").selectValue).toBe("");
  });

  it("composes bounded path/query flags while exposing no cross-tab deleted option", () => {
    const url = new URL(inventoryListingPath({ ...scope, dsl: 'search~"a&b"', runIds: "run-a,run-b", includeDeleted: true }, "opaque+cursor"), "http://synthetic.invalid");
    expect(url.pathname).toBe("/projects/synthetic-project/inventory/items");
    expect(Object.fromEntries(url.searchParams)).toEqual({ limit: "200", cursor: "opaque+cursor", run_ids: "run-a,run-b", include_deleted: "true", query_dsl: 'search~"a&b"' });
    expect(new URL(inventoryListingPath({ ...scope, tab: "resources", includeDeleted: true }, null), "http://synthetic.invalid").searchParams.has("include_deleted")).toBe(false);
    expect(inventoryScopeKey(scope)).not.toBe(inventoryScopeKey({ ...scope, generation: 2 }));
  });
});
