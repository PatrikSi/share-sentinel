import { Profiler, type ReactNode } from "react";
import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { useInventoryListing, type InventoryListingLoader } from "@/lib/use-inventory-listing";
import type { InventoryListingScope } from "@/lib/inventory-view-query";

const scope: InventoryListingScope = { projectId: "project-a", generation: 1, tab: "items", dsl: "", runIds: "", includeDeleted: false };
function deferred<T>() {
  let resolve!: (value: T) => void, reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
const page = (name: string, next: string | null = null) => ({ items: [{ id: 1, name }], next_cursor: next });
function mount(loader: InventoryListingLoader) {
  return renderHook((props: { scope: InventoryListingScope; refreshNonce: number; enabled: boolean }) => useInventoryListing({ ...props, loader }), {
    initialProps: { scope, refreshNonce: 0, enabled: true },
  });
}

describe("useInventoryListing request and cursor ownership", () => {
  it("moves next/back/known page using server cursors without inventing unknown pages", async () => {
    const loader = vi.fn(async (path: string) => {
      const cursor = new URL(path, "http://synthetic.invalid").searchParams.get("cursor");
      return cursor === "page-two" ? page("second", "page-three") : cursor === "page-three" ? page("third") : page("first", "page-two");
    });
    const view = mount(loader);
    await waitFor(() => expect(view.result.current.items[0]?.name).toBe("first"));
    act(() => view.result.current.moveNext());
    await waitFor(() => expect(view.result.current.items[0]?.name).toBe("second"));
    expect(view.result.current.cursorHistory).toEqual([null]);
    act(() => view.result.current.moveToPage(3));
    await waitFor(() => expect(view.result.current.items[0]?.name).toBe("third"));
    expect(view.result.current.cursorHistory).toEqual([null, "page-two"]);
    act(() => view.result.current.moveToPage(1));
    await waitFor(() => expect(view.result.current.items[0]?.name).toBe("first"));
    expect(view.result.current.cursorHistory).toEqual([]);
    act(() => view.result.current.moveToPage(8));
    expect(loader).toHaveBeenCalledTimes(4);
    act(() => view.result.current.moveNext());
    await waitFor(() => expect(view.result.current.items[0]?.name).toBe("second"));
    act(() => view.result.current.movePrev());
    await waitFor(() => expect(view.result.current.items[0]?.name).toBe("first"));
  });

  it.each([
    ["DSL", { dsl: 'ext=".csv"' }], ["tab", { tab: "resources" }],
    ["runs", { runIds: "run-b" }], ["project", { projectId: "project-b" }],
    ["generation", { generation: 2 }], ["deleted", { includeDeleted: true }],
  ] as Array<[string, Partial<InventoryListingScope>]>) ("resets cursor before requesting a changed%s scope", async (_label, change) => {
    const loader = vi.fn(async (_path: string) => page("row", "old-cursor"));
    const view = mount(loader);
    await waitFor(() => expect(view.result.current.items).toHaveLength(1));
    act(() => view.result.current.moveNext());
    await waitFor(() => expect(loader).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(view.result.current.loading).toBe(false));
    view.rerender({ scope: { ...scope, ...change }, refreshNonce: 0, enabled: true });
    await waitFor(() => expect(loader).toHaveBeenCalledTimes(3));
    expect(new URL(loader.mock.calls[2][0], "http://synthetic.invalid").searchParams.has("cursor")).toBe(false);
    expect(view.result.current.cursorHistory).toEqual([]);
  });

  it("rejects a late ignored-abort success after a newer query is confirmed", async () => {
    const old = deferred<unknown>(), current = deferred<unknown>();
    const loader = vi.fn().mockReturnValueOnce(old.promise).mockReturnValueOnce(current.promise);
    const view = mount(loader);
    await waitFor(() => expect(loader).toHaveBeenCalledTimes(1));
    view.rerender({ scope: { ...scope, dsl: 'search~"new"' }, refreshNonce: 0, enabled: true });
    await waitFor(() => expect(loader).toHaveBeenCalledTimes(2));
    expect(loader.mock.calls[0][1].signal.aborted).toBe(true);
    await act(async () => current.resolve(page("current")));
    expect(view.result.current.items[0]?.name).toBe("current");
    await act(async () => old.resolve(page("foreign-old")));
    expect(view.result.current.items[0]?.name).toBe("current");
  });

  it("does not replace current rows or error with an older ignored-abort failure", async () => {
    const old = deferred<unknown>();
    const loader = vi.fn().mockReturnValueOnce(old.promise).mockResolvedValue(page("current"));
    const view = mount(loader);
    await waitFor(() => expect(loader).toHaveBeenCalledTimes(1));
    view.rerender({ scope: { ...scope, projectId: "project-b" }, refreshNonce: 0, enabled: true });
    await waitFor(() => expect(view.result.current.items[0]?.name).toBe("current"));
    await act(async () => old.reject(new Error("older failed request")));
    expect(view.result.current.items[0]?.name).toBe("current");
    expect(view.result.current.error).toBeNull();
  });

  it.each([401, 403])("withdraws current%d results and automatic requests until an explicit fresh retry", async (status) => {
    const loader = vi.fn().mockResolvedValueOnce(page("authorized", "cursor-two"))
      .mockRejectedValueOnce(Object.assign(new Error("Access denied"), { status }))
      .mockResolvedValue(page("fresh-read-proof"));
    const view = mount(loader);
    await waitFor(() => expect(view.result.current.items[0]?.name).toBe("authorized"));
    view.rerender({ scope, refreshNonce: 1, enabled: true });
    await waitFor(() => expect(view.result.current.denied).toBe(true));
    expect(view.result.current.items).toEqual([]);
    expect(view.result.current.nextCursor).toBeNull();
    expect(view.result.current.lastLoadedAt).toBeNull();
    view.rerender({ scope: { ...scope, tab: "resources" }, refreshNonce: 1, enabled: true });
    await act(async () => {});
    expect(loader).toHaveBeenCalledTimes(2);
    view.rerender({ scope, refreshNonce: 2, enabled: true });
    await waitFor(() => expect(view.result.current.items[0]?.name).toBe("fresh-read-proof"));
    expect(view.result.current.denied).toBe(false);
    expect(new URL(loader.mock.calls[2][0], "http://synthetic.invalid").searchParams.has("cursor")).toBe(false);
  });

  it("rejects a pending listing after a parallel current scope denial", async () => {
    const pending = deferred<unknown>();
    const loader = vi.fn().mockReturnValue(pending.promise);
    const view = mount(loader);
    await waitFor(() => expect(loader).toHaveBeenCalledTimes(1));
    act(() => view.result.current.withdraw("Scope access denied"));
    await act(async () => pending.resolve(page("must-not-reappear")));
    expect(view.result.current.denied).toBe(true);
    expect(view.result.current.items).toEqual([]);
    expect(view.result.current.error).toBe("Scope access denied");
  });

  it("hides results synchronously across disabled/re-enabled admission and requires a fresh read", async () => {
    const next = deferred<unknown>();
    const loader = vi.fn().mockResolvedValueOnce(page("first", "page-two"))
      .mockResolvedValueOnce(page("old")) .mockReturnValueOnce(next.promise);
    const view = mount(loader);
    await waitFor(() => expect(view.result.current.items[0]?.name).toBe("first"));
    act(() => view.result.current.moveNext());
    await waitFor(() => expect(view.result.current.items[0]?.name).toBe("old"));
    view.rerender({ scope, refreshNonce: 0, enabled: false });
    expect(view.result.current.items).toEqual([]);
    view.rerender({ scope, refreshNonce: 0, enabled: true });
    expect(view.result.current.items).toEqual([]);
    await waitFor(() => expect(loader).toHaveBeenCalledTimes(3));
    expect(new URL(loader.mock.calls[2][0], "http://synthetic.invalid").searchParams.has("cursor")).toBe(false);
    expect(view.result.current.cursorHistory).toEqual([]);
    await act(async () => next.resolve(page("fresh")));
    expect(view.result.current.items[0]?.name).toBe("fresh");
  });

  it("reports malformed pages and never treats them as an empty successful result", async () => {
    const view = mount(vi.fn().mockResolvedValue({ items: "invalid", next_cursor: null }));
    await waitFor(() => expect(view.result.current.error).toMatch(/valid bounded page/));
    expect(view.result.current.items).toEqual([]);
    expect(view.result.current.lastLoadedAt).toBeNull();
  });
});

it("does not even admit a queued loader after synchronous access withdrawal", async () => {
  const loader = vi.fn().mockResolvedValue(page("not-admitted"));
  const view = mount(loader);
  view.rerender({ scope, refreshNonce: 0, enabled: false });
  await act(async () => {});
  expect(loader).not.toHaveBeenCalled();
  expect(view.result.current.items).toEqual([]);
});

it("ignores an older project denial action after a different project is confirmed", async () => {
  const loader = vi.fn().mockResolvedValue(page("authorized"));
  const view = mount(loader);
  await waitFor(() => expect(view.result.current.items).toHaveLength(1));
  const oldDenial = view.result.current.withdraw;
  view.rerender({ scope: { ...scope, projectId: "project-b" }, refreshNonce: 0, enabled: true });
  await waitFor(() => expect(loader).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(view.result.current.loading).toBe(false));
  act(() => oldDenial("Old project denied"));
  expect(view.result.current.items).toHaveLength(1);
  expect(view.result.current.loading).toBe(false);
  expect(view.result.current.denied).toBe(false);
});

it("applies a retained current-project denial to the latest query admission without a stuck spinner", async () => {
  const loader = vi.fn().mockResolvedValue(page("authorized"));
  const view = mount(loader);
  await waitFor(() => expect(view.result.current.items).toHaveLength(1));
  const currentProjectDenial = view.result.current.withdraw;
  view.rerender({ scope: { ...scope, dsl: 'search~"new"' }, refreshNonce: 1, enabled: true });
  await waitFor(() => expect(loader).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(view.result.current.loading).toBe(false));
  act(() => currentProjectDenial("Current project denied"));
  expect(view.result.current.denied).toBe(true);
  expect(view.result.current.loading).toBe(false);
  expect(view.result.current.items).toEqual([]);
});

it("ignores retained cursor actions after a later query or access withdrawal", async () => {
  const loader = vi.fn(async (path: string) => {
    const url = new URL(path, "http://synthetic.invalid"), project = url.pathname.includes("project-b") ? "b" : "a";
    return page(project + (url.searchParams.has("cursor") ? "-second" : "-first"), project + "-next");
  });
  const view = mount(loader);
  await waitFor(() => expect(view.result.current.items[0]?.name).toBe("a-first"));
  const oldNext = view.result.current.moveNext;
  view.rerender({ scope: { ...scope, projectId: "project-b" }, refreshNonce: 0, enabled: true });
  await waitFor(() => expect(view.result.current.items[0]?.name).toBe("b-first"));
  act(() => view.result.current.moveNext());
  await waitFor(() => expect(view.result.current.items[0]?.name).toBe("b-second"));
  act(() => oldNext());
  await act(async () => {});
  expect(view.result.current.items[0]?.name).toBe("b-second");
  expect(loader).toHaveBeenCalledTimes(3);
  const latestNext = view.result.current.moveNext;
  act(() => { view.result.current.withdraw("Current project denied"); latestNext(); });
  expect(view.result.current.denied).toBe(true);
  expect(view.result.current.cursorHistory).toEqual([]);
  expect(loader).toHaveBeenCalledTimes(3);
});


it("rejects repeated or previously visited server cursors without inventing a page and offers recovery", async () => {
  const loader = vi.fn(async (path: string) => {
    const cursor = new URL(path, "http://synthetic.invalid").searchParams.get("cursor");
    return cursor === "two" ? page("second", "three") : cursor === "three" ? page("third", "two") : page("first", "two");
  });
  const view = mount(loader);
  await waitFor(() => expect(view.result.current.loading).toBe(false));
  act(() => view.result.current.moveNext());
  await waitFor(() => expect(view.result.current.items[0]?.name).toBe("second"));
  act(() => view.result.current.moveNext());
  await waitFor(() => expect(view.result.current.items[0]?.name).toBe("third"));
  expect(view.result.current.paginationNotice).toMatch(/repeated/);
  expect(view.result.current.nextCursor).toBeNull();
  act(() => view.result.current.moveNext());
  expect(view.result.current.cursorHistory).toEqual([null, "two"]);
  expect(loader).toHaveBeenCalledTimes(3);
  act(() => view.result.current.moveToPage(1));
  await waitFor(() => expect(view.result.current.items[0]?.name).toBe("first"));
  expect(view.result.current.paginationNotice).toBeNull();
});

it("does not advance from a response whose next cursor equals the current cursor", async () => {
  const loader = vi.fn(async () => page("same", "same-cursor"));
  const view = mount(loader);
  await waitFor(() => expect(view.result.current.loading).toBe(false));
  act(() => view.result.current.moveNext());
  await waitFor(() => expect(loader).toHaveBeenCalledTimes(2));
  await waitFor(() => expect(view.result.current.loading).toBe(false));
  act(() => view.result.current.moveNext());
  expect(view.result.current.cursorHistory).toHaveLength(1);
  expect(view.result.current.paginationNotice).toMatch(/repeated/);
  expect(loader).toHaveBeenCalledTimes(2);
});

it("caps retained navigation at100 pages without silently claiming the collection is complete", async () => {
  let count = 0;
  const loader = vi.fn(async () => page("row-" + ++count, "next-" + count));
  const view = mount(loader);
  await waitFor(() => expect(view.result.current.loading).toBe(false));
  for (let index = 0; index < 99; index++) await act(async () => view.result.current.moveNext());
  expect(view.result.current.cursorHistory).toHaveLength(99);
  expect(view.result.current.paginationNotice).toMatch(/further records may exist/);
  expect(view.result.current.nextCursor).toBeNull();
  act(() => view.result.current.moveNext());
  expect(loader).toHaveBeenCalledTimes(100);
});

it("rejects an oversized server cursor instead of retaining it", async () => {
  const view = mount(vi.fn().mockResolvedValue(page("not-admitted", "c".repeat(8193))));
  await waitFor(() => expect(view.result.current.error).toMatch(/valid bounded page/));
  expect(view.result.current.items).toEqual([]);
  expect(view.result.current.nextCursor).toBeNull();
});

it("avoids an extra loading commit for initial and refreshed listing requests", async () => {
  const first = deferred<unknown>(), second = deferred<unknown>();
  const loader = vi.fn().mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
  const commits = vi.fn();
  const wrapper = ({ children }: { children: ReactNode }) => <Profiler id="listing" onRender={commits}>{children}</Profiler>;
  const view = renderHook(({ refreshNonce }) => useInventoryListing({ scope, refreshNonce, loader }), { initialProps: { refreshNonce: 0 }, wrapper });
  await waitFor(() => expect(loader).toHaveBeenCalledTimes(1));
  expect(view.result.current.loading).toBe(true);
  expect(view.result.current.items).toEqual([]);
  expect(commits).toHaveBeenCalledTimes(1);
  await act(async () => first.resolve(page("initial")));
  expect(commits).toHaveBeenCalledTimes(2);
  view.rerender({ refreshNonce: 1 });
  await waitFor(() => expect(loader).toHaveBeenCalledTimes(2));
  expect(view.result.current.loading).toBe(true);
  expect(view.result.current.items).toEqual([]);
  expect(commits).toHaveBeenCalledTimes(3);
  await act(async () => second.resolve(page("refreshed")));
  expect(view.result.current.items[0]?.name).toBe("refreshed");
  expect(commits).toHaveBeenCalledTimes(4);
});

it("clears prior rows while a replacement loader revalidates the same request", async () => {
  const replacement = deferred<unknown>();
  const loader = vi.fn().mockResolvedValue(page("initial"));
  const nextLoader = vi.fn().mockReturnValue(replacement.promise);
  const view = renderHook(({ fetchPage }) => useInventoryListing({ scope, refreshNonce: 0, loader: fetchPage }), { initialProps: { fetchPage: loader } });
  await waitFor(() => expect(view.result.current.items[0]?.name).toBe("initial"));
  view.rerender({ fetchPage: nextLoader });
  await waitFor(() => expect(nextLoader).toHaveBeenCalledTimes(1));
  expect(view.result.current.loading).toBe(true);
  expect(view.result.current.items).toEqual([]);
  await act(async () => replacement.resolve(page("revalidated")));
  expect(view.result.current.items[0]?.name).toBe("revalidated");
});
