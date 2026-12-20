import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { markSessionAnonymous, markSessionAuthenticated, markSessionError, type SessionUser } from "@/lib/auth";
import { useSettledPolling } from "@/lib/use-settled-polling";

const user: SessionUser = { id: "reader", email: "reader@example.test", is_active: true, is_sysadmin: false, is_approved: true, approved_at: null, approved_by_user_id: null, ui_theme: "system" };

describe("settled scoped polling", () => {
  let visible: DocumentVisibilityState;
  let online: boolean;
  beforeEach(() => {
    vi.useFakeTimers();
    vi.spyOn(Math, "random").mockReturnValue(0.5);
    visible = "visible";
    online = true;
    vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visible);
    vi.spyOn(navigator, "onLine", "get").mockImplementation(() => online);
    markSessionAuthenticated(user);
  });
  afterEach(() => { cleanup(); markSessionAnonymous(); vi.useRealTimers(); vi.restoreAllMocks(); });
  const advance = async (ms: number) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); };

  it("pauses while hidden or offline and revalidates once when active again", async () => {
    const run = vi.fn(async () => undefined);
    renderHook(() => useSettledPolling({ enabled: true, scope: "project-a", intervalMs: 1000, run }));
    visible = "hidden";
    act(() => document.dispatchEvent(new Event("visibilitychange")));
    await advance(10_000);
    expect(run).not.toHaveBeenCalled();
    visible = "visible";
    act(() => document.dispatchEvent(new Event("visibilitychange")));
    await advance(0);
    expect(run).toHaveBeenCalledTimes(1);
    online = false;
    act(() => window.dispatchEvent(new Event("offline")));
    await advance(10_000);
    expect(run).toHaveBeenCalledTimes(1);
    online = true;
    act(() => window.dispatchEvent(new Event("online")));
    await advance(0);
    expect(run).toHaveBeenCalledTimes(2);
  });

  it("waits for settlement and never overlaps a slow request", async () => {
    let finish!: () => void;
    const run = vi.fn(() => new Promise<void>((resolve) => { finish = resolve; }));
    renderHook(() => useSettledPolling({ enabled: true, scope: "project-a", intervalMs: 1000, run }));
    await advance(1000);
    await advance(10_000);
    expect(run).toHaveBeenCalledTimes(1);
    await act(async () => finish());
    await advance(999);
    expect(run).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(run).toHaveBeenCalledTimes(2);
  });

  it("aborts a superseded project or authentication generation and stops terminal work", async () => {
    const signals: AbortSignal[] = [];
    const run = vi.fn((signal: AbortSignal) => { signals.push(signal); return new Promise<void>(() => undefined); });
    const view = renderHook(({ scope, enabled }) => useSettledPolling({ enabled, scope, intervalMs: 1000, run }), { initialProps: { scope: "project-a", enabled: true } });
    await advance(1000);
    view.rerender({ scope: "project-b", enabled: true });
    expect(signals[0].aborted).toBe(true);
    await advance(1000);
    act(() => { markSessionAnonymous(); markSessionAuthenticated(user); });
    expect(signals[1].aborted).toBe(true);
    await advance(1000);
    view.rerender({ scope: "project-b", enabled: false });
    expect(signals[2].aborted).toBe(true);
    await advance(60_000);
    expect(run).toHaveBeenCalledTimes(3);
  });

  it("backs off after failures without immediately retrying a request", async () => {
    const run = vi.fn().mockRejectedValueOnce(new Error("unavailable")).mockRejectedValueOnce(new Error("unavailable")).mockResolvedValue(undefined);
    renderHook(() => useSettledPolling({ enabled: true, scope: "project-a", intervalMs: 1000, run }));
    await advance(1000);
    await advance(1999);
    expect(run).toHaveBeenCalledTimes(1);
    await advance(1);
    expect(run).toHaveBeenCalledTimes(2);
    await advance(3999);
    expect(run).toHaveBeenCalledTimes(2);
    await advance(1);
    expect(run).toHaveBeenCalledTimes(3);
  });

  it("never starts another tick after logout or a session error while the view remains mounted", async () => {
    const signals: AbortSignal[] = [];
    const run = vi.fn(async (signal: AbortSignal) => { signals.push(signal); });
    renderHook(() => useSettledPolling({ enabled: true, scope: "project-a", intervalMs: 1000, run }));
    await advance(1000);
    act(() => markSessionAnonymous());
    await advance(60_000);
    act(() => window.dispatchEvent(new Event("online")));
    await advance(1000);
    expect(run).toHaveBeenCalledTimes(1);
    act(() => markSessionAuthenticated(user));
    await advance(1000);
    expect(run).toHaveBeenCalledTimes(2);
    act(() => markSessionError("Session check unavailable"));
    await advance(60_000);
    expect(run).toHaveBeenCalledTimes(2);
  });
});
