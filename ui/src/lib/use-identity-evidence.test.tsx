import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import {
  markSessionAnonymous,
  markSessionAuthenticated,
  resetSession,
  type SessionUser,
} from "@/lib/auth";
import { useIdentityEvidence } from "@/lib/use-identity-evidence";
import {
  edgePageFixture,
  IDENTITY_PROJECT,
  IDENTITY_RUN,
  identityExplanationFixture,
  identitySnapshot,
  membershipPathsFixture,
  nodePageFixture,
  snapshotListFixture,
} from "@/test/identity-fixtures";

const { fetchMock } = vi.hoisted(() => ({ fetchMock: vi.fn() }));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiFetch: fetchMock,
}));
const user: SessionUser = {
  id: "reader-a",
  email: "synthetic@example.test",
  is_active: true,
  is_sysadmin: false,
  is_approved: true,
  approved_at: null,
  approved_by_user_id: null,
  ui_theme: "system",
};
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}
function routed(path: string) {
  const url = new URL(path, "http://fixture"),
    pathname = url.pathname;
  if (pathname.endsWith("/identity-snapshots")) return snapshotListFixture();
  if (pathname.endsWith("/nodes")) return nodePageFixture(url.searchParams.get("kind") || "all");
  if (pathname.endsWith("/edges")) return edgePageFixture();
  if (pathname.endsWith("/membership-paths")) return membershipPathsFixture();
  if (pathname.endsWith("/identity-explanation")) return identityExplanationFixture();
  throw Error("Unexpected synthetic identity read");
}
function mount(onAccessDenied = vi.fn()) {
  return {
    ...renderHook(
      (props: { projectId: string; runId: string }) =>
        useIdentityEvidence({ ...props, resourceId: 7, onAccessDenied }),
      { initialProps: { projectId: IDENTITY_PROJECT, runId: IDENTITY_RUN } },
    ),
    onAccessDenied,
  };
}
async function selectSubject(hook: ReturnType<typeof mount>) {
  await waitFor(() => expect(hook.result.current.snapshots?.items).toHaveLength(1));
  act(() => hook.result.current.chooseSnapshot(hook.result.current.snapshots!.items[0]));
  await waitFor(() => expect(hook.result.current.subjects?.items).toHaveLength(2));
  act(() => hook.result.current.chooseSubject(hook.result.current.subjects!.items[0]));
}

describe("view-local identity evidence request lifecycle", () => {
  beforeEach(() => {
    resetSession();
    markSessionAuthenticated(user);
    fetchMock.mockReset();
    fetchMock.mockImplementation(async (path: string) => routed(path));
  });
  it("loads scoped lists and only performs each explicit audited analysis action", async () => {
    const hook = mount();
    await selectSubject(hook);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(hook.result.current.explanation).toBeNull();
    await act(async () => {
      await hook.result.current.explain();
    });
    expect(hook.result.current.explanation?.effective_decision).toBe("unknown");
    await act(async () => {
      await hook.result.current.loadGroups();
    });
    act(() => hook.result.current.chooseGroup(hook.result.current.groups!.items[0]));
    await act(async () => {
      await hook.result.current.inspectPaths();
    });
    expect(hook.result.current.paths?.state).toBe("observed_path");
    await act(async () => {
      await hook.result.current.loadEdges();
    });
    expect(hook.result.current.edges?.items).toHaveLength(1);
    expect(fetchMock).toHaveBeenCalledTimes(6);
  });
  it("withdraws current private evidence on any fresh denial and rejects a late sibling success", async () => {
    const sibling = deferred<ReturnType<typeof edgePageFixture>>();
    const hook = mount();
    await selectSubject(hook);
    await act(async () => {
      await hook.result.current.explain();
    });
    fetchMock.mockImplementation((path: string) =>
      path.includes("/edges?")
        ? sibling.promise
        : path.includes("kind=group")
          ? Promise.reject(new ApiError("Scope denied", 403))
          : Promise.resolve(routed(path)),
    );
    act(() => {
      void hook.result.current.loadEdges();
    });
    await act(async () => {
      await hook.result.current.loadGroups();
    });
    expect(hook.onAccessDenied).toHaveBeenCalledTimes(1);
    expect(hook.result.current.withdrawn).toBe(true);
    expect(hook.result.current.snapshots).toBeNull();
    expect(hook.result.current.explanation).toBeNull();
    await act(async () => {
      sibling.resolve(edgePageFixture());
    });
    expect(hook.result.current.edges).toBeNull();
  });
  it("ignores a previous scope's denial after a project/run transition", async () => {
    const old = deferred<ReturnType<typeof snapshotListFixture>>();
    fetchMock.mockReturnValueOnce(old.promise);
    const hook = mount();
    const nextProject = "88888888-8888-4888-8888-888888888888",
      nextRun = "99999999-9999-4999-8999-999999999999";
    const body = snapshotListFixture();
    body.project_id = nextProject;
    body.run_id = nextRun;
    body.items[0].run_id = nextRun;
    body.items[0].snapshot_key = "Current scope snapshot";
    fetchMock.mockResolvedValue(body);
    hook.rerender({ projectId: nextProject, runId: nextRun });
    await waitFor(() =>
      expect(hook.result.current.snapshots?.items[0].snapshot_key).toBe("Current scope snapshot"),
    );
    await act(async () => {
      old.reject(new ApiError("Old scope missing", 404));
    });
    expect(hook.result.current.snapshots?.items[0].snapshot_key).toBe("Current scope snapshot");
    expect(hook.onAccessDenied).not.toHaveBeenCalled();
  });
  it("hides data on logout without polling and does not reuse it across same-user logout/login", async () => {
    const hook = mount();
    await selectSubject(hook);
    const calls = fetchMock.mock.calls.length;
    act(() => markSessionAnonymous());
    expect(hook.result.current.snapshots).toBeNull();
    expect(hook.result.current.subject).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(calls);
    act(() => markSessionAuthenticated(user));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(calls + 1));
    expect(hook.result.current.subject).toBeNull();
    await waitFor(() => expect(hook.result.current.snapshots?.items).toHaveLength(1));
  });
  it("rejects a late explanation after the selected subject changes, even when transport ignores abort", async () => {
    const old = deferred<ReturnType<typeof identityExplanationFixture>>();
    const hook = mount();
    await selectSubject(hook);
    fetchMock.mockImplementation((path: string) =>
      path.includes("/identity-explanation?") ? old.promise : Promise.resolve(routed(path)),
    );
    act(() => {
      void hook.result.current.explain();
    });
    const signal = fetchMock.mock.calls.at(-1)![1].signal as AbortSignal;
    act(() => hook.result.current.chooseSubject(hook.result.current.subjects!.items[1]));
    expect(signal.aborted).toBe(true);
    await act(async () => {
      old.resolve(identityExplanationFixture());
    });
    expect(hook.result.current.explanation).toBeNull();
  });
  it("discards expired continuation state and requires explicit reload without replaying the cursor", async () => {
    const hook = mount();
    await selectSubject(hook);
    fetchMock.mockImplementation((path: string) =>
      path.includes("cursor=expired")
        ? Promise.reject(new ApiError("Page expired", 400, "IDENTITY_CURSOR_INVALID"))
        : Promise.resolve(routed(path)),
    );
    await act(async () => {
      await hook.result.current.loadSubjects("expired", [null]);
    });
    expect(hook.result.current.snapshots).toBeNull();
    expect(hook.result.current.subject).toBeNull();
    expect(hook.result.current.subjects).toBeNull();
    expect(hook.result.current.failures.subjects?.reload).toBe(true);
    expect(
      fetchMock.mock.calls.filter(([path]) => String(path).includes("cursor=expired")),
    ).toHaveLength(1);
    await act(async () => {
      await hook.result.current.reload();
    });
    expect(hook.result.current.snapshots?.items).toHaveLength(1);
    expect(hook.result.current.subject).toBeNull();
    expect(
      fetchMock.mock.calls.filter(([path]) => String(path).includes("cursor=expired")),
    ).toHaveLength(1);
  });
  it("stops repeated and excessive page history without issuing another read", async () => {
    const hook = mount();
    await selectSubject(hook);
    const calls = fetchMock.mock.calls.length;
    act(() => {
      void hook.result.current.loadSubjects("same", [null, "same"]);
    });
    expect(hook.result.current.failures.subjects?.title).toBe("Identity pagination stopped");
    act(() => {
      void hook.result.current.loadSubjects("next", Array(101).fill(null));
    });
    expect(fetchMock).toHaveBeenCalledTimes(calls);
  });
  it("shows unsupported/unfinalized snapshot metadata without automatically fetching node details", async () => {
    const hook = mount();
    await waitFor(() => expect(hook.result.current.snapshots).not.toBeNull());
    act(() =>
      hook.result.current.chooseSnapshot({
        ...identitySnapshot,
        supported: false,
        contract: "unsupported_v2",
        issuer: null,
        scope_kind: "unsupported",
      }),
    );
    expect(hook.result.current.snapshot?.supported).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    act(() => hook.result.current.chooseSnapshot({ ...identitySnapshot, digest: null }));
    expect(hook.result.current.snapshot?.digest).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
  it("does not let an older parallel read downgrade newer displayed snapshot quality", async () => {
    const old = deferred<ReturnType<typeof identityExplanationFixture>>();
    const hook = mount();
    await selectSubject(hook);
    fetchMock.mockImplementation((path: string) => {
      if (path.includes("identity-explanation?")) return old.promise;
      if (path.includes("/edges?")) {
        const value = edgePageFixture();
        value.snapshot.freshness = "clock_questionable";
        return Promise.resolve(value);
      }
      return Promise.resolve(routed(path));
    });
    act(() => {
      void hook.result.current.explain();
    });
    await act(async () => {
      await hook.result.current.loadEdges();
    });
    expect(hook.result.current.snapshot?.freshness).toBe("clock_questionable");
    await act(async () => {
      old.resolve(identityExplanationFixture());
    });
    expect(hook.result.current.explanation).not.toBeNull();
    expect(hook.result.current.snapshot?.freshness).toBe("clock_questionable");
  });
});
