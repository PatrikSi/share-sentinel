import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { markSessionAnonymous, markSessionAuthenticated, type SessionUser } from "@/lib/auth";
import { useRunBrowser } from "./use-run-browser";
import { useRunCursor } from "./use-run-collection";

const { fetchMock } = vi.hoisted(() => ({ fetchMock: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiFetch: fetchMock }));
const user = (id = "actor-a", is_sysadmin = false): SessionUser => ({
  id,
  email: `${id}@example.invalid`,
  is_sysadmin,
  is_active: true,
  is_approved: true,
  approved_at: null,
  approved_by_user_id: null,
  ui_theme: "system",
});
const initial = {
  projectId: "project-a",
  runId: "run-a",
  activeTab: "explore",
  reloadNonce: 0,
  available: true,
};
const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((a, b) => {
    resolve = a;
    reject = b;
  });
  return { promise, resolve, reject };
};
const page = (items: unknown[], next_cursor: string | null = null) => ({ items, next_cursor });
const url = (path: string) => new URL(path, "http://fixture.invalid");
function normal(path: string) {
  const u = url(path);
  if (u.pathname.endsWith("/endpoints"))
    return page(
      [
        { id: u.searchParams.has("cursor") ? 3 : 1, endpoint_key: "source-a" },
        ...(u.searchParams.has("cursor") ? [] : [{ id: 2, endpoint_key: "source-b" }]),
      ],
      u.searchParams.has("cursor") ? null : "source-page-2",
    );
  if (u.pathname.endsWith("/resources"))
    return page([{ id: Number(u.pathname.split("/").at(-2)) * 10, name: "Documents" }]);
  if (u.pathname.endsWith("/search/items"))
    return page(
      [{ id: 99, path: "result.txt", is_dir: false }],
      u.searchParams.has("cursor") ? null : "search-page-2",
    );
  if (u.pathname.endsWith("/items"))
    return page(
      [{ id: Number(u.pathname.split("/").at(-2)) * 10, path: "file.txt", is_dir: false }],
      u.searchParams.has("cursor") ? null : "item-page-2",
    );
  throw new Error("Unexpected synthetic route");
}
const requests = (suffix: string) =>
  fetchMock.mock.calls.map(([path]) => url(path)).filter((u) => u.pathname.endsWith(suffix));

describe("run browser controller", () => {
  beforeEach(() => {
    fetchMock.mockReset();
    fetchMock.mockImplementation(async (path: string) => normal(path));
    localStorage.clear();
    markSessionAuthenticated(user());
  });

  it("keeps independent cursor stacks, clears descendants on parent change, and never combines a new filter with an old cursor", async () => {
    const { result } = renderHook(() => useRunBrowser(initial));
    await waitFor(() => expect(result.current.items[0]?.id).toBe(100));
    act(() => result.current.nextItem());
    await waitFor(() => expect(result.current.itemPage).toBe(2));
    act(() => result.current.selectEndpoint(2));
    expect(result.current.items).toEqual([]);
    expect(result.current.selectedResource).toBeNull();
    await waitFor(() => expect(result.current.items[0]?.id).toBe(200));
    expect(result.current.itemPage).toBe(1);
    act(() => result.current.nextEndpoint());
    await waitFor(() => expect(result.current.selectedEndpoint).toBe(3));
    expect(result.current.endpointPage).toBe(2);
    act(() => result.current.setEndpointSearch("new filter"));
    expect(result.current.endpoints).toEqual([]);
    await waitFor(() =>
      expect(requests("/endpoints").some((u) => u.searchParams.get("search") === "new filter")).toBe(
        true,
      ),
    );
    const filtered = requests("/endpoints").filter((u) => u.searchParams.get("search") === "new filter");
    expect(filtered).toHaveLength(1);
    expect(filtered[0].searchParams.has("cursor")).toBe(false);
    expect(result.current.endpointPage).toBe(1);
  });

  it("ignores a delayed child response and failure after a different parent has loaded", async () => {
    const old = deferred<unknown>();
    fetchMock.mockImplementation((path: string) =>
      path.includes("/endpoints/1/resources") ? old.promise : Promise.resolve(normal(path)),
    );
    const { result } = renderHook(() => useRunBrowser(initial));
    await waitFor(() => expect(result.current.selectedEndpoint).toBe(1));
    act(() => result.current.selectEndpoint(2));
    await waitFor(() => expect(result.current.items[0]?.id).toBe(200));
    await act(async () => old.reject(Object.assign(new Error("Old denied response"), { status: 403 })));
    expect(result.current.items[0]?.id).toBe(200);
    expect(result.current.accessError).toBeNull();
  });

  it("retains one confirmed scoped page across tab changes without duplicate requests", async () => {
    const { result, rerender } = renderHook((props) => useRunBrowser(props), { initialProps: initial });
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    const count = fetchMock.mock.calls.length;
    rerender({ ...initial, activeTab: "search" });
    await waitFor(() => expect(result.current.globalItems).toHaveLength(1));
    rerender(initial);
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    expect(fetchMock.mock.calls.length).toBe(count + 1);
  });

  it("serializes all search filters and resets pagination before applying a saved preset", async () => {
    const { result } = renderHook(() => useRunBrowser({ ...initial, activeTab: "search" }));
    await waitFor(() => expect(result.current.globalItems).toHaveLength(1));
    act(() => result.current.nextGlobal());
    await waitFor(() => expect(result.current.globalPage).toBe(2));
    act(() =>
      result.current.applySavedQuery({
        id: "local",
        label: "SharePoint",
        q: "report",
        ext: ".csv",
        provider: "sharepoint",
        exposure: "ANONYMOUS",
        includeDeleted: true,
      }),
    );
    await waitFor(() =>
      expect(requests("/search/items").some((u) => u.searchParams.get("q") === "report")).toBe(true),
    );
    const filtered = requests("/search/items").filter((u) => u.searchParams.get("q") === "report");
    expect(filtered).toHaveLength(1);
    expect(Object.fromEntries(filtered[0].searchParams)).toEqual({
      limit: "200",
      q: "report",
      ext: ".csv",
      provider: "sharepoint",
      exposure: "ANONYMOUS",
      include_deleted: "true",
    });
    expect(result.current.globalPage).toBe(1);
  });

  it("withdraws all browser rows on a current denial and waits for an explicit fresh retry", async () => {
    let deny = false;
    fetchMock.mockImplementation(async (path: string) => {
      if (deny && path.includes("/resources/10/items"))
        throw Object.assign(new Error("Access denied (Request ID: synthetic)"), { status: 403 });
      return normal(path);
    });
    const { result } = renderHook(() => useRunBrowser(initial));
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    deny = true;
    act(() => result.current.nextItem());
    await waitFor(() => expect(result.current.accessError).toMatch(/Access denied/));
    expect(result.current.endpoints).toEqual([]);
    expect(result.current.resources).toEqual([]);
    expect(result.current.items).toEqual([]);
    const count = fetchMock.mock.calls.length;
    act(() => result.current.setEndpointSearch("changed while denied"));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 350));
    });
    expect(fetchMock.mock.calls.length).toBe(count);
    deny = false;
    act(() => result.current.retry());
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    expect(result.current.accessError).toBeNull();
  });

  it.each(["route", "logout-login", "same-user-login", "profile"])(
    "hides the old scope and rejects stale responses across %s",
    async (boundary) => {
      const stale = deferred<unknown>(),
        fresh = deferred<unknown>();
      let calls = 0;
      fetchMock.mockImplementation((path: string) =>
        path.includes("/endpoints?")
          ? ++calls === 1
            ? stale.promise
            : fresh.promise
          : Promise.resolve(normal(path)),
      );
      const { result, rerender } = renderHook((props) => useRunBrowser(props), {
        initialProps: initial,
      });
      await waitFor(() => expect(calls).toBe(1));
      if (boundary === "route") rerender({ ...initial, projectId: "project-b", runId: "run-b" });
      else
        act(() => {
          if (boundary === "profile") markSessionAuthenticated(user("actor-a", true));
          else {
            markSessionAnonymous();
            markSessionAuthenticated(user(boundary === "same-user-login" ? "actor-a" : "actor-b"));
          }
        });
      expect(result.current.endpoints).toEqual([]);
      await waitFor(() => expect(calls).toBe(2));
      await act(async () => fresh.resolve(page([{ id: 2, endpoint_key: "current" }])));
      await waitFor(() => expect(result.current.items[0]?.id).toBe(200));
      await act(async () =>
        stale.reject(Object.assign(new Error("Old denied request"), { status: 401 })),
      );
      expect(result.current.endpoints[0]?.endpoint_key).toBe("current");
      expect(result.current.accessError).toBeNull();
    },
  );

  it("does not resurrect a former run's confirmed page after A→B→A", async () => {
    const pending = deferred<unknown>();
    const { result, rerender } = renderHook((props) => useRunBrowser(props), { initialProps: initial });
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    fetchMock.mockImplementation(() => pending.promise);
    rerender({ ...initial, runId: "run-b" });
    expect(result.current.endpoints).toEqual([]);
    rerender(initial);
    expect(result.current.endpoints).toEqual([]);
    await waitFor(() => expect(requests("/endpoints")).toHaveLength(3));
  });

  it("withdraws already displayed rows immediately on a same-user security-profile change", async () => {
    const pending = deferred<unknown>();
    const { result } = renderHook(() => useRunBrowser(initial));
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    fetchMock.mockImplementation(() => pending.promise);
    act(() => markSessionAuthenticated(user("actor-a", true)));
    expect(result.current.endpoints).toEqual([]);
    expect(result.current.resources).toEqual([]);
    expect(result.current.items).toEqual([]);
    expect(result.current.selectedEndpoint).toBeNull();
    expect(result.current.selectedResource).toBeNull();
  });

  it.each(["is_active", "is_approved"] as const)(
    "stops new private reads when the current account loses%s",
    async (flag) => {
      const { result } = renderHook(() => useRunBrowser(initial));
      await waitFor(() => expect(result.current.items).toHaveLength(1));
      const calls = fetchMock.mock.calls.length;
      act(() => markSessionAuthenticated({ ...user(), [flag]: false }));
      expect(result.current.endpoints).toEqual([]);
      expect(result.current.resources).toEqual([]);
      expect(result.current.items).toEqual([]);
      await act(async () => {});
      expect(fetchMock.mock.calls.length).toBe(calls);
    },
  );

  it("reports malformed pages as unavailable and performs a fresh request on explicit retry", async () => {
    fetchMock.mockResolvedValueOnce({ next_cursor: null });
    const { result } = renderHook(() => useRunBrowser(initial));
    await waitFor(() => expect(result.current.endpointsError).toMatch(/not a page of records/));
    expect(result.current.endpoints).toEqual([]);
    expect(result.current.selectedEndpoint).toBeNull();
    act(() => result.current.retry());
    await waitFor(() => expect(result.current.items).toHaveLength(1));
    expect(result.current.endpointsError).toBeNull();
  });

  it("rejects an oversized endpoint page without rendering partial records or selecting a parent", async () => {
    fetchMock.mockResolvedValueOnce(
      page(Array.from({ length: 101 }, (_, id) => ({ id: id + 1, endpoint_key: "oversized" }))),
    );
    const { result } = renderHook(() => useRunBrowser(initial));
    await waitFor(() =>
      expect(result.current.endpointsError).toMatch(/exceeded the requested page bound/),
    );
    expect(result.current.endpoints).toEqual([]);
    expect(result.current.selectedEndpoint).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("recovers malformed local preferences and preserves an unsaved query when storage is blocked", async () => {
    const key = "share_sentinel_saved_queries_actor-a_project-a_run-a";
    localStorage.setItem(key, "malformed{");
    const { result } = renderHook(() => useRunBrowser({ ...initial, activeTab: "search" }));
    await waitFor(() => expect(result.current.savedQueryError).toMatch(/presets were ignored/));
    expect(result.current.savedQueries).toEqual([]);
    act(() => {
      result.current.setGlobalQuery("private authored query");
      result.current.setSavedQueryLabel("Useful query");
    });
    const block = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("Browser storage disabled");
    });
    try {
      act(() => result.current.saveCurrentQuery());
      expect(result.current.savedQueryError).toMatch(/preset was not saved/);
      expect(result.current.globalQuery).toBe("private authored query");
      expect(result.current.savedQueryLabel).toBe("Useful query");
      expect(result.current.savedQueries).toEqual([]);
    } finally {
      block.mockRestore();
    }
    act(() => result.current.saveCurrentQuery());
    expect(result.current.savedQueries[0]?.q).toBe("private authored query");
    act(() => markSessionAuthenticated(user("actor-b")));
    expect(result.current.savedQueries).toEqual([]);
    expect(result.current.globalQuery).toBe("");
  });

  it("creates distinct usable browser-local presets when randomUUID is unavailable on the origin", () => {
    vi.stubGlobal("crypto", {});
    try {
      const { result } = renderHook(() => useRunBrowser({ ...initial, activeTab: "search" }));
      act(() => {
        result.current.setGlobalQuery("one");
        result.current.setSavedQueryLabel("First");
      });
      act(() => result.current.saveCurrentQuery());
      act(() => {
        result.current.setGlobalQuery("two");
        result.current.setSavedQueryLabel("Second");
      });
      act(() => result.current.saveCurrentQuery());
      expect(result.current.savedQueries).toHaveLength(2);
      expect(new Set(result.current.savedQueries.map((query) => query.id)).size).toBe(2);
      act(() => result.current.removeSavedQuery(result.current.savedQueries[0].id));
      expect(result.current.savedQueries.map((query) => query.label)).toEqual(["Second"]);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});

describe("run cursor scope", () => {
  it("resets on every query scope change and bounds/rejects repeated cursors", () => {
    const { result, rerender } = renderHook(({ scope }) => useRunCursor(scope), {
      initialProps: { scope: "a" },
    });
    act(() => result.current.next("page2"));
    expect(result.current.history).toEqual([null]);
    rerender({ scope: "b" });
    expect(result.current.cursor).toBeNull();
    rerender({ scope: "a" });
    expect(result.current.cursor).toBeNull();
    for (let n = 0; n < 110; n++) act(() => result.current.next(`page-${n}`));
    expect(result.current.history).toHaveLength(99);
    act(() => result.current.previous());
    const cursor = result.current.cursor;
    act(() => result.current.next(cursor));
    expect(result.current.cursor).toBe(cursor);
  });
});
