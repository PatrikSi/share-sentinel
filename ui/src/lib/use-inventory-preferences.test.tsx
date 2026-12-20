import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useColumnPreference, useInventoryDensity } from "@/lib/use-inventory-preferences";

const config = { storageKey: "columns-v2", legacyStorageKey: "columns-v1", options: [{ key: "name" }, { key: "path" }, { key: "connection" }], fallback: ["name"], migrationDefaults: ["connection"] };
describe("display preferences", () => {
  beforeEach(() => localStorage.clear());
  afterEach(() => vi.restoreAllMocks());
  it("migrates only allowed legacy columns, deduplicates and preserves the last visible column", () => {
    localStorage.setItem("columns-v1", JSON.stringify(["path", "path", "unknown"]));
    const view = renderHook(() => useColumnPreference(config));
    expect(view.result.current.columns).toEqual(["path", "connection"]);
    act(() => view.result.current.move("connection", -1));
    expect(view.result.current.columns).toEqual(["connection", "path"]);
    act(() => view.result.current.toggle("path"));
    act(() => view.result.current.toggle("connection"));
    expect(view.result.current.columns).toEqual(["connection"]);
    expect(JSON.parse(localStorage.getItem("columns-v2")!)).toEqual(["connection"]);
  });
  it("falls back safely when storage is corrupt and keeps changes usable when writes fail", () => {
    localStorage.setItem("columns-v2", "broken");
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new DOMException("Storage full", "QuotaExceededError"); });
    const view = renderHook(() => ({ columns: useColumnPreference(config), density: useInventoryDensity() }));
    expect(view.result.current.columns.columns).toEqual(["name"]);
    expect(view.result.current.columns.warning).toContain("only until the page is closed");
    act(() => view.result.current.density.setDensity("comfortable"));
    expect(view.result.current.density.density).toBe("comfortable");
    expect(view.result.current.density.warning).toContain("only until the page is closed");
  });
});
