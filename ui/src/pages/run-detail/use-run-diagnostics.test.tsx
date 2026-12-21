import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { markSessionAnonymous, markSessionAuthenticated, type SessionUser } from "@/lib/auth";
import type { RunInfo } from "./types";
import { useRunDiagnostics } from "./use-run-diagnostics";

const { fetchMock } = vi.hoisted(() => ({ fetchMock: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiFetch: fetchMock }));
const user: SessionUser = {
  id: "actor-a",
  email: "synthetic@example.invalid",
  is_sysadmin: false,
  is_active: true,
  is_approved: true,
  approved_at: null,
  approved_by_user_id: null,
  ui_theme: "system",
};
const issue = {
  id: 1,
  category: "issue",
  severity: "error",
  code: "AUTH_FAILED",
  message: "Collection issue",
  endpoint_key: "source-a",
  resource_name: "Documents",
  path: "/synthetic",
  created_at: "2026-12-20T12:00:00Z",
};
const connection = {
  ...issue,
  id: 20,
  category: "connection_observation",
  message: "Historical connection observation",
};
const run: RunInfo = {
  id: "run-a",
  name: "Synthetic run",
  description: null,
  status: "COMPLETE",
  created_at: issue.created_at,
  artifact_size: null,
  artifact_sha256: null,
  artifact_content_type: null,
  target_scope: {},
  ingest_progress: {},
  summary: {
    endpoints: 0,
    resources: 0,
    items: 0,
    errors: 65_538,
    actionable_issues: 2,
    connection_observations: 65_536,
  },
};
const initial = {
  projectId: "project-a",
  runId: "run-a",
  run,
  activeTab: "issues",
  reloadNonce: 0,
  initialCategory: "issue" as const,
};
const requests = () => fetchMock.mock.calls.map(([path]) => new URL(path, "http://fixture.invalid"));
const deferred = () => {
  let resolve!: (value: unknown) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise((a, b) => {
    resolve = a;
    reject = b;
  });
  return { promise, resolve, reject };
};
function normal(path: string) {
  const u = new URL(path, "http://fixture.invalid"),
    category = u.searchParams.get("category");
  return {
    items:
      category === "connection_observation"
        ? [connection]
        : category === "all"
          ? [issue, connection]
          : u.searchParams.has("cursor")
            ? [{ ...issue, id: 2 }]
            : [issue],
    next_cursor: u.searchParams.has("cursor") ? null : "page-2",
  };
}

describe("run diagnostics controller", () => {
  beforeEach(() => {
    fetchMock.mockReset();
    fetchMock.mockImplementation(async (path: string) => normal(path));
    markSessionAuthenticated(user);
  });

  it("resets cursor/severity on category changes and keeps connection observations distinct", async () => {
    const { result } = renderHook(() => useRunDiagnostics(initial));
    await waitFor(() => expect(result.current.selectedIssue?.id).toBe(1));
    act(() => result.current.nextIssue());
    await waitFor(() => expect(result.current.selectedIssue?.id).toBe(2));
    act(() => result.current.setIssueSeverity("error"));
    await waitFor(() => expect(requests().at(-1)?.searchParams.get("severity")).toBe("error"));
    act(() => result.current.changeDiagnosticCategory("connection_observation"));
    await waitFor(() => expect(result.current.selectedIssue?.id).toBe(20));
    expect(result.current.issueSeverity).toBe("all");
    expect(result.current.issuePage).toBe(1);
    expect(result.current.diagnosticCount).toBe(65_536);
    expect(result.current.issuePreview).toEqual([]);
    const selected = requests().filter(
      (u) => u.searchParams.get("category") === "connection_observation",
    );
    expect(selected).toHaveLength(1);
    expect(selected[0].searchParams.has("cursor")).toBe(false);
    expect(selected[0].searchParams.has("severity")).toBe(false);
  });

  it("does not fetch an issue preview for a connection-only overview and uses fresh server-side category/search pages", async () => {
    const props = {
      ...initial,
      activeTab: "overview",
      run: { ...run, summary: { ...run.summary, errors: 65_536, actionable_issues: 0 } },
    };
    const { result, rerender } = renderHook((p) => useRunDiagnostics(p), { initialProps: props });
    expect(fetchMock).not.toHaveBeenCalled();
    act(() => result.current.openDiagnostics("connection_observation"));
    rerender({ ...props, activeTab: "issues" });
    await waitFor(() => expect(result.current.selectedIssue?.id).toBe(20));
    act(() => result.current.nextIssue());
    await waitFor(() => expect(result.current.issuePage).toBe(2));
    act(() => result.current.setIssueSearch("timeout"));
    expect(result.current.issues).toEqual([]);
    await waitFor(() => expect(requests().at(-1)?.searchParams.get("search")).toBe("timeout"));
    expect(requests().at(-1)?.searchParams.get("category")).toBe("connection_observation");
    expect(requests().at(-1)?.searchParams.has("cursor")).toBe(false);
  });

  it("preserves the explicitly selected overview issue when opening a fresh diagnostics page", async () => {
    fetchMock.mockResolvedValue({ items: [issue, { ...issue, id: 2 }], next_cursor: null });
    const { result, rerender } = renderHook((p) => useRunDiagnostics(p), {
      initialProps: { ...initial, activeTab: "overview" },
    });
    await waitFor(() => expect(result.current.issuePreview).toHaveLength(2));
    act(() => {
      result.current.openDiagnostics("issue");
      result.current.setSelectedIssueId(2);
    });
    rerender(initial);
    await waitFor(() => expect(result.current.selectedIssue?.id).toBe(2));
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("ignores an obsolete denied read after a new run and an ignored AbortSignal", async () => {
    const old = deferred();
    fetchMock.mockImplementation((path: string) =>
      path.includes("/runs/run-a/") ? old.promise : Promise.resolve(normal(path)),
    );
    const { result, rerender } = renderHook((p) => useRunDiagnostics(p), { initialProps: initial });
    rerender({ ...initial, runId: "run-b", run: { ...run, id: "run-b" } });
    await waitFor(() => expect(result.current.issues).toHaveLength(1));
    await act(async () => old.reject(Object.assign(new Error("Old access denied"), { status: 403 })));
    expect(result.current.issuesError).toBeNull();
    expect(result.current.selectedIssue?.message).toBe("Collection issue");
  });

  it("withdraws current denied data until explicit retry even if live summary counts change", async () => {
    let deny = false;
    fetchMock.mockImplementation(async (path: string) => {
      if (deny) throw Object.assign(new Error("Current access denied"), { status: 403 });
      return normal(path);
    });
    const { result, rerender } = renderHook((p) => useRunDiagnostics(p), { initialProps: initial });
    await waitFor(() => expect(result.current.issues).toHaveLength(1));
    deny = true;
    act(() => result.current.nextIssue());
    await waitFor(() => expect(result.current.issuesError).toBe("Current access denied"));
    const count = fetchMock.mock.calls.length;
    rerender({ ...initial, run: { ...run, summary: { ...run.summary, actionable_issues: 3 } } });
    expect(result.current.issues).toEqual([]);
    expect(fetchMock.mock.calls.length).toBe(count);
    deny = false;
    act(() => result.current.retry());
    await waitFor(() => expect(result.current.issues).toHaveLength(1));
    expect(result.current.issuesError).toBeNull();
  });

  it("immediately hides records and selections on logout, with no background retry", async () => {
    const { result } = renderHook(() => useRunDiagnostics(initial));
    await waitFor(() => expect(result.current.selectedIssue).not.toBeNull());
    const count = fetchMock.mock.calls.length;
    act(() => markSessionAnonymous());
    expect(result.current.issues).toEqual([]);
    expect(result.current.selectedIssue).toBeNull();
    expect(fetchMock.mock.calls.length).toBe(count);
  });

  it("rejects diagnostics beyond the requested 50 records without presenting a partial selected record", async () => {
    fetchMock.mockResolvedValueOnce({
      items: Array.from({ length: 51 }, (_, n) => ({ ...issue, id: n + 1 })),
      next_cursor: null,
    });
    const { result } = renderHook(() => useRunDiagnostics(initial));
    await waitFor(() => expect(result.current.issuesError).toMatch(/exceeded the requested page bound/));
    expect(result.current.issues).toEqual([]);
    expect(result.current.selectedIssue).toBeNull();
    expect(result.current.issuePreview).toEqual([]);
  });
});
