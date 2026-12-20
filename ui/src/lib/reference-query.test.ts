import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { markSessionAnonymous, markSessionAuthenticated, sessionGeneration, type SessionUser } from "@/lib/auth";
import { referenceKey, referenceQueries, type ReferenceScope } from "@/lib/reference-query";

const user: SessionUser = { id: "reader-a", email: "reader@example.test", is_active: true, is_sysadmin: false, is_approved: true, approved_at: null, approved_by_user_id: null, ui_theme: "system" };
const scope = (overrides: Partial<ReferenceScope> = {}): ReferenceScope => ({ subjectId: user.id, generation: sessionGeneration(), projectId: "project-a", kind: "finding-policy-catalog", parameters: "", snapshot: "current", schema: 1, ...overrides });
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>((done) => { resolve = done; }); return { promise, resolve }; }

describe("bounded scoped reference reads", () => {
  beforeEach(() => { referenceQueries.activateProject("project-a"); referenceQueries.clear(); markSessionAuthenticated(user); });
  afterEach(() => { markSessionAnonymous(); referenceQueries.clear(); vi.restoreAllMocks(); });

  it("coalesces concurrent reference subscribers and gives each a separate value", async () => {
    const pending = deferred<{ items: string[] }>();
    const loader = vi.fn(() => pending.promise);
    const first = referenceQueries.request(scope(), loader);
    const second = referenceQueries.request(scope(), loader);
    await Promise.resolve();
    expect(loader).toHaveBeenCalledTimes(1);
    pending.resolve({ items: ["policy"] });
    const [a, b] = await Promise.all([first, second]);
    a.items.push("local edit");
    expect(b.items).toEqual(["policy"]);
    expect(referenceQueries.snapshot<{ items: string[] }>(scope())?.value.items).toEqual(["policy"]);
  });

  it("never replaces fresh server admission with a retained snapshot", async () => {
    const loader = vi.fn(async () => ({ items: ["policy"] }));
    await referenceQueries.request(scope(), loader);
    expect(referenceQueries.snapshot(scope())).not.toBeNull();
    await referenceQueries.request(scope(), loader);
    expect(loader).toHaveBeenCalledTimes(2);
  });

  it("cancels one subscriber without aborting another and aborts when no readers remain", async () => {
    const pending = deferred<string>();
    let shared!: AbortSignal;
    const loader = vi.fn((signal: AbortSignal) => { shared = signal; return pending.promise; });
    const controller = new AbortController();
    const first = referenceQueries.request(scope(), loader, controller.signal);
    const second = referenceQueries.request(scope(), loader);
    await Promise.resolve();
    controller.abort();
    await expect(first).rejects.toMatchObject({ name: "AbortError" });
    expect(shared.aborted).toBe(false);
    pending.resolve("policy");
    await expect(second).resolves.toBe("policy");
    const last = new AbortController();
    const isolated = referenceQueries.request(scope(), loader, last.signal);
    await Promise.resolve();
    last.abort();
    await expect(isolated).rejects.toMatchObject({ name: "AbortError" });
    expect(shared.aborted).toBe(true);
  });

  it("purges and rejects pending reads at logout/login, even for the same subject", async () => {
    const originalScope = scope();
    await referenceQueries.request(originalScope, async () => "old reference");
    const pending = deferred<string>();
    const oldRequest = referenceQueries.request(originalScope, () => pending.promise);
    await Promise.resolve();
    markSessionAnonymous();
    markSessionAuthenticated(user);
    await expect(oldRequest).rejects.toMatchObject({ name: "AbortError" });
    pending.resolve("late reference");
    expect(referenceQueries.snapshot(originalScope)).toBeNull();
    expect(referenceQueries.snapshot(scope())).toBeNull();
    markSessionAnonymous();
    markSessionAuthenticated({ ...user, id: "reader-b" });
    await expect(referenceQueries.request(originalScope, async () => "wrong actor")).rejects.toMatchObject({ name: "AbortError" });
  });

  it("separates filters, cursors, snapshots and projects and clears denied reads", async () => {
    await referenceQueries.request(scope(), async () => "old reference");
    for (const other of [scope({ parameters: "cursor=next" }), scope({ parameters: "q=other" }), scope({ snapshot: "next" }), scope({ schema: 2 }), scope({ projectId: "project-b" })]) {
      expect(referenceQueries.snapshot(other)).toBeNull();
      expect(referenceKey(other)).not.toBe(referenceKey(scope()));
    }
    await expect(referenceQueries.request(scope(), async () => { throw Object.assign(new Error("forbidden"), { status: 403 }); })).rejects.toThrow("forbidden");
    expect(referenceQueries.snapshot(scope())).toBeNull();
    await referenceQueries.request(scope(), async () => "restored");
    referenceQueries.activateProject("project-b");
    expect(referenceQueries.snapshot(scope())).toBeNull();
  });

  it("expires snapshots, refuses oversized entries and bounds retained keys", async () => {
    let now = 1000;
    vi.spyOn(Date, "now").mockImplementation(() => now);
    await referenceQueries.request(scope(), async () => "reference");
    now += 15_001;
    expect(referenceQueries.snapshot(scope())).toBeNull();
    await referenceQueries.request(scope(), async () => "x".repeat(256 * 1024));
    expect(referenceQueries.snapshot(scope())).toBeNull();
    for (let index = 0; index < 33; index += 1) await referenceQueries.request(scope({ parameters: `cursor=${index}` }), async () => index);
    expect(referenceQueries.snapshot(scope({ parameters: "cursor=0" }))).toBeNull();
    expect(referenceQueries.snapshot(scope({ parameters: "cursor=32" }))?.value).toBe(32);
  });
});
