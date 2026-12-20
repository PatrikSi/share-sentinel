import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  bootstrapSession, logoutSession, markSessionAnonymous, markSessionAuthenticated,
  refreshSession, resetSession, sessionGeneration, type SessionUser,
} from "@/lib/auth";
import { CSRF_COOKIE_NAME } from "@/lib/runtime-config";

const userA: SessionUser = {
  id: "user-a", email: "a@example.com", is_active: true, is_sysadmin: false,
  is_approved: true, approved_at: null, approved_by_user_id: null, ui_theme: "system",
};
const userB: SessionUser = { ...userA, id: "user-b", email: "b@example.com" };
function response(user: SessionUser) {
  return new Response(JSON.stringify(user), { headers: { "content-type": "application/json" } });
}
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

describe("Authentication request generations", () => {
  beforeEach(() => { resetSession(); document.cookie = `${CSRF_COOKIE_NAME}=; Max-Age=0; Path=/`; });
  afterEach(() => { resetSession(); vi.unstubAllGlobals(); document.cookie = `${CSRF_COOKIE_NAME}=; Max-Age=0; Path=/`; });

  it("discards a bootstrap user after a later explicit login", async () => {
    const pending = deferred<Response>();
    vi.stubGlobal("fetch", vi.fn().mockReturnValue(pending.promise));
    const bootstrap = bootstrapSession();
    markSessionAuthenticated(userB);
    pending.resolve(response(userA));
    expect(await bootstrap).toMatchObject({ status: "authenticated", user: { id: userB.id } });
  });

  it("does not undo an explicit anonymous transition with a stale bootstrap user", async () => {
    const pending = deferred<Response>();
    vi.stubGlobal("fetch", vi.fn().mockReturnValue(pending.promise));
    const bootstrap = bootstrapSession();
    markSessionAnonymous("sessions_revoked");
    pending.resolve(response(userA));
    expect(await bootstrap).toMatchObject({ status: "anonymous", user: null, securityChange: "sessions_revoked" });
  });

  it("does not replace a later login with an old bootstrap failure", async () => {
    const pending = deferred<Response>();
    vi.stubGlobal("fetch", vi.fn().mockReturnValue(pending.promise));
    const bootstrap = bootstrapSession();
    markSessionAuthenticated(userB);
    pending.reject(new TypeError("Connection lost"));
    expect(await bootstrap).toMatchObject({ status: "authenticated", user: { id: userB.id }, error: null });
  });

  it("does not fetch an old bootstrap identity after a later login during refresh", async () => {
    document.cookie = `${CSRF_COOKIE_NAME}=synthetic-csrf; Path=/`;
    const pending = deferred<Response>();
    const started = deferred<void>();
    const fetchMock = vi.fn().mockResolvedValueOnce(new Response("{}", { status: 401 }))
      .mockImplementationOnce(() => { started.resolve(); return pending.promise; });
    vi.stubGlobal("fetch", fetchMock);
    const bootstrap = bootstrapSession();
    await started.promise;
    markSessionAuthenticated(userB);
    pending.resolve(new Response("{}"));
    expect(await bootstrap).toMatchObject({ status: "authenticated", user: { id: userB.id } });
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("scopes refresh deduplication to the current login and preserves a newer pending cache", async () => {
    const old = deferred<Response>();
    const current = deferred<Response>();
    const fetchMock = vi.fn().mockReturnValueOnce(old.promise).mockReturnValueOnce(current.promise);
    vi.stubGlobal("fetch", fetchMock);
    markSessionAuthenticated(userA);
    const first = refreshSession();
    markSessionAnonymous();
    markSessionAuthenticated(userB);
    const second = refreshSession();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    old.resolve(new Response("{}"));
    expect(await first).toBe(false);
    const deduplicated = refreshSession();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    current.resolve(new Response("{}"));
    expect(await second).toBe(true);
    expect(await deduplicated).toBe(true);
  });

  it("keeps newer bootstrap deduplication when an invalidated bootstrap completes", async () => {
    const old = deferred<Response>();
    const current = deferred<Response>();
    const fetchMock = vi.fn().mockReturnValueOnce(old.promise).mockReturnValueOnce(current.promise);
    vi.stubGlobal("fetch", fetchMock);
    const first = bootstrapSession();
    resetSession();
    const second = bootstrapSession();
    old.resolve(response(userA));
    expect(await first).toMatchObject({ status: "unknown", user: null });
    const deduplicated = bootstrapSession();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    current.resolve(response(userB));
    expect(await second).toMatchObject({ status: "authenticated", user: { id: userB.id } });
    expect(await deduplicated).toMatchObject({ status: "authenticated", user: { id: userB.id } });
  });

  it("keeps the generation stable for same-session user updates and token refresh", async () => {
    markSessionAuthenticated(userA);
    const original = sessionGeneration();
    markSessionAuthenticated({ ...userA, ui_theme: "dark", email: "updated@example.test" });
    expect(sessionGeneration()).toBe(original);
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("{}")));
    expect(await refreshSession()).toBe(true);
    expect(sessionGeneration()).toBe(original);
    markSessionAnonymous();
    markSessionAuthenticated(userA);
    expect(sessionGeneration()).toBeGreaterThan(original);
  });

  it.each(["is_sysadmin", "is_active", "is_approved"] as const)("invalidates earlier request ownership when the same user's %s security profile changes", (field) => {
    markSessionAuthenticated(userA);
    const previous = sessionGeneration();
    const changed = { ...userA, [field]: !userA[field] };
    markSessionAuthenticated(changed);
    expect(sessionGeneration()).toBeGreaterThan(previous);
    const current = sessionGeneration();
    markSessionAuthenticated({ ...changed, ui_theme: "dark" });
    expect(sessionGeneration()).toBe(current);
  });

  it("rejects an old sign-out completion without replacing a later signed-in user", async () => {
    const pending = deferred<Response>();
    vi.stubGlobal("fetch", vi.fn().mockReturnValue(pending.promise));
    markSessionAuthenticated(userA);
    const logout = logoutSession();
    markSessionAnonymous();
    markSessionAuthenticated(userB);
    pending.resolve(new Response("{}"));
    await expect(logout).rejects.toThrow("session changed");
    expect(await bootstrapSession()).toMatchObject({ status: "authenticated", user: { id: userB.id } });
  });
});
