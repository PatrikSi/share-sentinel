import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { markSessionAnonymous, markSessionAuthenticated, type SessionUser } from "@/lib/auth";
import { referenceQueries } from "@/lib/reference-query";
import { usePolicyCatalog } from "@/lib/use-policy-catalog";

const { apiFetchMock } = vi.hoisted(() => ({ apiFetchMock: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiFetch: apiFetchMock }));
vi.mock("@/lib/runtime-config", () => ({ API_BASE: "/api", REFERENCE_QUERY_REUSE: true }));
const user: SessionUser = { id: "reader-a", email: "reader@example.test", is_active: true, is_sysadmin: false, is_approved: true, approved_at: null, approved_by_user_id: null, ui_theme: "system" };
const policy = { id: "example", title: "A descriptive policy", version: 1, severity: "low", enabled: true };
function deferred<T>() { let resolve!: (value: T) => void; let reject!: (error: unknown) => void; const promise = new Promise<T>((a, b) => { resolve = a; reject = b; }); return { promise, resolve, reject }; }

describe("policy catalog presentation", () => {
  beforeEach(() => { apiFetchMock.mockReset(); referenceQueries.clear(); markSessionAuthenticated(user); });
  afterEach(() => { markSessionAnonymous(); referenceQueries.clear(); });

  it("labels retained choices while making a fresh server request and withdraws them on denial", async () => {
    apiFetchMock.mockResolvedValueOnce({ items: [policy] });
    const first = renderHook(() => usePolicyCatalog("project-a"));
    await waitFor(() => expect(first.result.current.policies).toEqual([policy]));
    first.unmount();
    const pending = deferred<unknown>();
    apiFetchMock.mockReturnValueOnce(pending.promise);
    const next = renderHook(() => usePolicyCatalog("project-a"));
    await waitFor(() => expect(apiFetchMock).toHaveBeenCalledTimes(2));
    expect(next.result.current.retained).toBe(true);
    expect(next.result.current.policies).toEqual([policy]);
    await act(async () => pending.reject(Object.assign(new Error("Project access denied"), { status: 403 })));
    expect(next.result.current.policies).toEqual([]);
    expect(next.result.current.retained).toBe(false);
    expect(next.result.current.policyError).toBe("Project access denied");
    next.unmount();
    apiFetchMock.mockResolvedValueOnce({ items: [] });
    const denied = renderHook(() => usePolicyCatalog("project-a"));
    expect(denied.result.current.policies).toEqual([]);
    await waitFor(() => expect(apiFetchMock).toHaveBeenCalledTimes(3));
  });

  it("hides prior project data immediately and rejects late completions across scopes", async () => {
    const pending = deferred<unknown>();
    apiFetchMock.mockResolvedValueOnce({ items: [policy] }).mockReturnValueOnce(pending.promise);
    const view = renderHook(({ projectId }) => usePolicyCatalog(projectId), { initialProps: { projectId: "project-a" } });
    await waitFor(() => expect(view.result.current.policies).toHaveLength(1));
    view.rerender({ projectId: "project-b" });
    expect(view.result.current.policies).toEqual([]);
    await waitFor(() => expect(apiFetchMock).toHaveBeenCalledTimes(2));
    apiFetchMock.mockResolvedValue({ items: [] });
    await act(async () => { markSessionAnonymous(); markSessionAuthenticated(user); });
    await act(async () => pending.resolve({ items: [policy] }));
    await waitFor(() => expect(view.result.current.policies).toEqual([]));
    expect(apiFetchMock.mock.calls[1][1].signal.aborted).toBe(true);
  });

  it("coalesces concurrent reference reads without coalescing any authority check", async () => {
    const pending = deferred<unknown>();
    apiFetchMock.mockReturnValueOnce(pending.promise);
    const one = renderHook(() => usePolicyCatalog("project-a"));
    const two = renderHook(() => usePolicyCatalog("project-a"));
    await waitFor(() => expect(apiFetchMock).toHaveBeenCalledTimes(1));
    one.unmount();
    expect(apiFetchMock.mock.calls[0][1].signal.aborted).toBe(false);
    await act(async () => pending.resolve({ items: [policy] }));
    expect(two.result.current.policies).toEqual([policy]);
    expect(apiFetchMock.mock.calls.every(([path]) => path.endsWith("/finding-policies"))).toBe(true);
  });
});
