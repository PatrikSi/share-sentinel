import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { useInventoryFacets } from "@/lib/use-inventory-facets";
import { useInventoryListing } from "@/lib/use-inventory-listing";

function deferred<T>() {
  let resolve!: (value: T) => void, reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
const facets = (ext: string, lower: boolean) => ({ items: [{ ext, count: 8 }], counts_are_lower_bounds: lower });
const scope = { projectId: "project-a", runIds: "", generation: 1, enabled: true };

describe("useInventoryFacets bounded current-scope counts", () => {
  it("keeps lower-bound claims and refetches only project/run/security scope", async () => {
    const loader = vi.fn().mockResolvedValueOnce(facets(".csv", true)).mockResolvedValue(facets(".txt", false));
    const notify = vi.fn();
    const view = renderHook((props) => useInventoryFacets({ ...props, loader, onAccessDenied: notify }), { initialProps: { ...scope, ignoredListingFilter: "one" } });
    await waitFor(() => expect(view.result.current.extensions[0]?.ext).toBe(".csv"));
    expect(view.result.current.countsLowerBound).toBe(true);
    view.rerender({ ...scope, ignoredListingFilter: "two" });
    await act(async () => {});
    expect(loader).toHaveBeenCalledTimes(1);
    view.rerender({ ...scope, generation: 2, ignoredListingFilter: "two" });
    expect(view.result.current.extensions).toEqual([]);
    await waitFor(() => expect(view.result.current.extensions[0]?.ext).toBe(".txt"));
    expect(view.result.current.countsLowerBound).toBe(false);
    expect(loader).toHaveBeenCalledTimes(2);
  });

  it("ignores a late aborted previous-run response and its coverage flag", async () => {
    const old = deferred<unknown>(), current = deferred<unknown>();
    const loader = vi.fn().mockReturnValueOnce(old.promise).mockReturnValueOnce(current.promise);
    const view = renderHook((props) => useInventoryFacets({ ...props, loader, onAccessDenied: vi.fn() }), { initialProps: scope });
    await waitFor(() => expect(loader).toHaveBeenCalledTimes(1));
    view.rerender({ ...scope, runIds: "new-run" });
    await waitFor(() => expect(loader).toHaveBeenCalledTimes(2));
    await act(async () => current.resolve(facets(".new", false)));
    await act(async () => old.resolve(facets(".old", true)));
    expect(view.result.current.extensions[0]?.ext).toBe(".new");
    expect(view.result.current.countsLowerBound).toBe(false);
  });

  it("withdraws current forbidden counts and does not restore them on re-admission", async () => {
    const loader = vi.fn().mockRejectedValueOnce(Object.assign(new Error("Scope denied"), { status: 403 })).mockResolvedValue(facets(".fresh", true));
    const notify = vi.fn();
    const view = renderHook((props) => useInventoryFacets({ ...props, loader, onAccessDenied: notify }), { initialProps: scope });
    await waitFor(() => expect(notify).toHaveBeenCalledWith("Scope denied"));
    expect(view.result.current.extensions).toEqual([]);
    view.rerender({ ...scope, enabled: false });
    expect(view.result.current.error).toBeNull();
    view.rerender(scope);
    expect(view.result.current.extensions).toEqual([]);
    await waitFor(() => expect(view.result.current.extensions[0]?.ext).toBe(".fresh"));
    expect(loader).toHaveBeenCalledTimes(2);
  });

  it("rejects malformed or oversized facet pages instead of claiming complete counts", async () => {
    const loader = vi.fn().mockResolvedValue({ items: Array.from({ length: 101 }, () => ({ ext: ".txt", count: 1 })), counts_are_lower_bounds: false });
    const view = renderHook(() => useInventoryFacets({ ...scope, loader, onAccessDenied: vi.fn() }));
    await waitFor(() => expect(view.result.current.error).toMatch(/valid bounded response/));
    expect(view.result.current.extensions).toEqual([]);
  });

  it("fences an ignored-abort listing success when the parallel facet request denies access", async () => {
    const listing = deferred<unknown>(), facet = deferred<unknown>();
    const loader = vi.fn((path: string) => path.includes("/extensions?") ? facet.promise : listing.promise);
    const view = renderHook(() => {
      const rows = useInventoryListing({ scope: { projectId: "project-a", generation: 1, tab: "items", dsl: "", runIds: "", includeDeleted: false }, refreshNonce: 0, loader });
      const counts = useInventoryFacets({ ...scope, enabled: !rows.denied, loader, onAccessDenied: rows.withdraw });
      return { rows, counts };
    });
    await waitFor(() => expect(loader).toHaveBeenCalledTimes(2));
    await act(async () => facet.reject(Object.assign(new Error("Current scope denied"), { status: 403 })));
    expect(view.result.current.rows.denied).toBe(true);
    await act(async () => listing.resolve({ items: [{ id: 1, name: "must-not-reappear" }], next_cursor: null }));
    expect(view.result.current.rows.items).toEqual([]);
    expect(view.result.current.counts.extensions).toEqual([]);
    expect(loader).toHaveBeenCalledTimes(2);
  });
});

it("does not admit queued facet work after synchronous access withdrawal", async () => {
  const loader = vi.fn().mockResolvedValue(facets(".not-admitted", false));
  const view = renderHook((props) => useInventoryFacets({ ...props, loader, onAccessDenied: vi.fn() }), { initialProps: scope });
  view.rerender({ ...scope, enabled: false });
  await act(async () => {});
  expect(loader).not.toHaveBeenCalled();
  expect(view.result.current.extensions).toEqual([]);
});
