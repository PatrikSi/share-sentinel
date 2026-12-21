import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { markSessionAuthenticated, type SessionUser } from "@/lib/auth";
import { RunDetailPage } from "@/pages/run-detail-page";

const { fetchMock, pollOptions } = vi.hoisted(() => ({
  fetchMock: vi.fn(),
  pollOptions: {
    current: null as null | { enabled: boolean; run: (signal: AbortSignal) => Promise<void> },
  },
}));
vi.mock("@/lib/use-settled-polling", () => ({
  useSettledPolling: (options: typeof pollOptions.current) => {
    pollOptions.current = options;
  },
}));
vi.mock("@/lib/api", () => ({ apiFetch: fetchMock }));
const user = (is_sysadmin = false): SessionUser => ({
  id: "actor-a",
  email: "synthetic@example.invalid",
  is_sysadmin,
  is_active: true,
  is_approved: true,
  approved_at: null,
  approved_by_user_id: null,
  ui_theme: "system",
});
const run = {
  id: "run-a",
  name: "Private synthetic run A",
  description: null,
  status: "COMPLETE",
  created_at: "2026-12-20T12:00:00Z",
  artifact_size: null,
  artifact_sha256: null,
  artifact_content_type: null,
  target_scope: {},
  ingest_progress: {},
  summary: {
    endpoints: 0,
    resources: 0,
    items: 0,
    errors: 0,
    actionable_issues: 0,
    connection_observations: 0,
  },
};
const baseline = { ...run, id: "baseline-a", name: "Earlier run", created_at: "2026-12-19T12:00:00Z" };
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
  const u = new URL(path, "http://fixture.invalid");
  if (u.pathname.endsWith("/my-role")) return { role: "admin" };
  if (u.pathname.endsWith("/activity")) return { items: [] };
  if (u.pathname.endsWith("/diff"))
    return {
      current_run: run,
      baseline_run: baseline,
      summary: {
        new_shares: 0,
        disappeared_shares: 0,
        changed_shares: 0,
        added_items: 0,
        removed_items: 0,
      },
      new_shares: [],
      disappeared_shares: [],
      item_churn: [],
    };
  if (u.pathname.endsWith("/runs")) return { items: [run, baseline] };
  if (u.pathname.endsWith("/endpoints"))
    return { items: [{ id: 1, endpoint_key: "synthetic-source" }], next_cursor: null };
  if (u.pathname.endsWith("/resources"))
    return { items: [{ id: 10, name: "Private documents" }], next_cursor: null };
  if (u.pathname.endsWith("/items"))
    return { items: [{ id: 100, path: "private-document.txt", is_dir: false }], next_cursor: null };
  if (u.pathname.endsWith("/run-b")) return { ...run, id: "run-b", name: "Current synthetic run B" };
  if (u.pathname.endsWith("/run-a")) return run;
  throw new Error("Unexpected synthetic route");
}
function Navigation() {
  const navigate = useNavigate(),
    location = useLocation();
  return (
    <>
      <output aria-label="Current route">{location.pathname}</output>
      <button onClick={() => navigate("/outside")}>Leave run</button>
      <button onClick={() => navigate("/projects/project-b/runs/run-b")}>Different run</button>
    </>
  );
}
function renderRun(view = "") {
  return render(
    <MemoryRouter initialEntries={[`/projects/project-a/runs/run-a${view}`]}>
      <Navigation />
      <Routes>
        <Route path="/projects/:projectId/runs/:runId" element={<RunDetailPage />} />
        <Route path="*" element={<p>Outside run</p>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("run route publication boundaries", () => {
  beforeEach(() => {
    fetchMock.mockReset();
    pollOptions.current = null;
    fetchMock.mockImplementation(async (path: string) => normal(path));
    localStorage.clear();
    window.history.replaceState(null, "", "/");
    markSessionAuthenticated(user());
  });

  it("withdraws already displayed metadata on a same-route security-profile change before the fresh run read settles", async () => {
    renderRun();
    expect(await screen.findByRole("heading", { name: run.name })).toBeInTheDocument();
    const pending = deferred();
    fetchMock.mockImplementation((path: string) =>
      path === "/projects/project-a/runs/run-a" ? pending.promise : Promise.resolve(normal(path)),
    );
    act(() => markSessionAuthenticated(user(true)));
    expect(screen.queryByRole("heading", { name: run.name })).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Loading run details" })).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.filter(([path]) => path === "/projects/project-a/runs/run-a"),
    ).toHaveLength(2);
    await act(async () => pending.resolve({ ...run, name: "Fresh profile-scoped run" }));
    expect(await screen.findByRole("heading", { name: "Fresh profile-scoped run" })).toBeInTheDocument();
  });

  it.each(["is_active", "is_approved"] as const)(
    "withdraws metadata and stops new page reads when the account loses%s",
    async (flag) => {
      renderRun();
      expect(await screen.findByRole("heading", { name: run.name })).toBeInTheDocument();
      const calls = fetchMock.mock.calls.length;
      act(() => markSessionAuthenticated({ ...user(), [flag]: false }));
      expect(screen.queryByRole("heading", { name: run.name })).not.toBeInTheDocument();
      await act(async () => {});
      expect(fetchMock.mock.calls.length).toBe(calls);
    },
  );

  it("admits only one comparison request from same-tick duplicate activation", async () => {
    const pending = deferred();
    fetchMock.mockImplementation((path: string, init?: RequestInit) =>
      init?.method === "POST" ? pending.promise : Promise.resolve(normal(path)),
    );
    renderRun("?view=diff");
    const button = await screen.findByRole("button", { name: "Start scalable resource comparison" });
    await waitFor(() => expect(button).toBeEnabled());
    act(() => {
      button.click();
      button.click();
    });
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
  });

  it.each(["unmount", "route"])(
    "does not replay or navigate an obsolete comparison outcome after %s",
    async (boundary) => {
      const pending = deferred();
      fetchMock.mockImplementation((path: string, init?: RequestInit) =>
        init?.method === "POST" ? pending.promise : Promise.resolve(normal(path)),
      );
      renderRun("?view=diff");
      const button = await screen.findByRole("button", { name: "Start scalable resource comparison" });
      await waitFor(() => expect(button).toBeEnabled());
      fireEvent.click(button);
      expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
      fireEvent.click(
        screen.getByRole("button", { name: boundary === "unmount" ? "Leave run" : "Different run" }),
      );
      const expected = boundary === "unmount" ? "/outside" : "/projects/project-b/runs/run-b";
      await waitFor(() => expect(screen.getByLabelText("Current route")).toHaveTextContent(expected));
      await act(async () => pending.resolve({ id: "old-comparison" }));
      expect(screen.getByLabelText("Current route")).toHaveTextContent(expected);
      expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
    },
  );

  it("preserves ambiguous creation outcomes and directs explicit reconciliation without an automatic retry", async () => {
    fetchMock.mockImplementation((path: string, init?: RequestInit) =>
      init?.method === "POST"
        ? Promise.reject(new Error("Response connection lost"))
        : Promise.resolve(normal(path)),
    );
    renderRun("?view=diff");
    const button = await screen.findByRole("button", { name: "Start scalable resource comparison" });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    expect(await screen.findByText(/creation outcome could not be confirmed/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Check comparison history" })).toHaveAttribute(
      "href",
      "/projects/project-a/changes",
    );
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
  });

  it("withdraws already displayed private run siblings after a current read denial and permits explicit fresh recovery", async () => {
    let deny = false;
    fetchMock.mockImplementation(async (path: string) => {
      if (deny && path.includes("/endpoints?"))
        throw Object.assign(new Error("Project access denied (Request ID: synthetic)"), { status: 403 });
      return normal(path);
    });
    renderRun("?view=explore");
    expect(await screen.findByText("private-document.txt")).toBeInTheDocument();
    deny = true;
    fireEvent.change(screen.getByRole("textbox", { name: "Search sites and endpoints in this run" }), {
      target: { value: "changed" },
    });
    expect(await screen.findByRole("heading", { name: "Run details unavailable" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: run.name })).not.toBeInTheDocument();
    expect(screen.queryByText("Private documents")).not.toBeInTheDocument();
    expect(screen.queryByText("private-document.txt")).not.toBeInTheDocument();
    deny = false;
    fireEvent.click(screen.getByRole("button", { name: "Retry run details" }));
    expect(await screen.findByText("private-document.txt")).toBeInTheDocument();
  });

  it("withdraws comparison write admission after a current forbidden response and rechecks the role explicitly", async () => {
    let revoked = false;
    fetchMock.mockImplementation(async (path: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        revoked = true;
        throw Object.assign(new Error("Mutation access denied"), { status: 403 });
      }
      if (revoked && path.endsWith("/my-role")) return { role: "viewer" };
      return normal(path);
    });
    renderRun("?view=diff");
    const button = await screen.findByRole("button", { name: "Start scalable resource comparison" });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    expect(await screen.findByText("Mutation access denied")).toBeInTheDocument();
    expect(button).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Retry access check" }));
    expect(
      await screen.findByText(/Viewer access can inspect existing comparisons/),
    ).toBeInTheDocument();
    expect(button).toBeDisabled();
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
  });
  it.each(["/my-role", "/runs", "/diff"])(
    "withdraws all run facts after a current private%s403 and rechecks on explicit retry",
    async (target) => {
      const pending = deferred();
      let deny = true;
      fetchMock.mockImplementation((path: string) =>
        new URL(path, "http://fixture.invalid").pathname.endsWith(target) && deny
          ? pending.promise
          : Promise.resolve(normal(path)),
      );
      renderRun("?view=diff");
      await screen.findByRole("heading", { name: run.name });
      await waitFor(() =>
        expect(
          fetchMock.mock.calls.some(([path]) =>
            new URL(String(path), "http://fixture.invalid").pathname.endsWith(target),
          ),
        ).toBe(true),
      );
      await act(async () =>
        pending.reject(Object.assign(new Error("Current private scope denied"), { status: 403 })),
      );
      expect(
        await screen.findByRole("heading", { name: "Run details unavailable" }),
      ).toBeInTheDocument();
      expect(screen.queryByRole("heading", { name: run.name })).not.toBeInTheDocument();
      deny = false;
      fireEvent.click(screen.getByRole("button", { name: "Retry run details" }));
      expect(await screen.findByRole("heading", { name: run.name })).toBeInTheDocument();
      await waitFor(() =>
        expect(screen.getByRole("button", { name: "Start scalable resource comparison" })).toBeEnabled(),
      );
    },
  );

  it("rejects an ignored-abort metadata success after a parallel current role denial", async () => {
    const metadata = deferred(),
      role = deferred();
    let pending = true;
    fetchMock.mockImplementation((path: string) =>
      pending && path === "/projects/project-a/runs/run-a"
        ? metadata.promise
        : pending && path.endsWith("/my-role")
          ? role.promise
          : Promise.resolve(normal(path)),
    );
    renderRun("?view=diff");
    await waitFor(() =>
      expect(fetchMock.mock.calls.some(([path]) => path.endsWith("/my-role"))).toBe(true),
    );
    await act(async () =>
      role.reject(Object.assign(new Error("Role denied before metadata"), { status: 403 })),
    );
    expect(await screen.findByRole("heading", { name: "Run details unavailable" })).toBeInTheDocument();
    await act(async () => metadata.resolve(run));
    expect(screen.queryByRole("heading", { name: run.name })).not.toBeInTheDocument();
    pending = false;
    fireEvent.click(screen.getByRole("button", { name: "Retry run details" }));
    expect(await screen.findByRole("heading", { name: run.name })).toBeInTheDocument();
  });

  it("does not navigate a pending write result after a parallel private read withdraws admission", async () => {
    const catalogue = deferred(),
      write = deferred();
    fetchMock.mockImplementation((path: string, init?: RequestInit) =>
      init?.method === "POST"
        ? write.promise
        : new URL(path, "http://fixture.invalid").pathname.endsWith("/runs")
          ? catalogue.promise
          : Promise.resolve(normal(path)),
    );
    renderRun("?view=diff");
    const button = await screen.findByRole("button", { name: "Start scalable resource comparison" });
    await waitFor(() => expect(button).toBeEnabled());
    fireEvent.click(button);
    await act(async () =>
      catalogue.reject(Object.assign(new Error("Scope revoked while writing"), { status: 403 })),
    );
    expect(await screen.findByRole("heading", { name: "Run details unavailable" })).toBeInTheDocument();
    await act(async () => write.resolve({ id: "obsolete-comparison" }));
    expect(screen.getByLabelText("Current route")).toHaveTextContent("/projects/project-a/runs/run-a");
    expect(screen.getByRole("heading", { name: "Run details unavailable" })).toBeInTheDocument();
  });

  it.each([403, 500])(
    "handles current polling%d with denial withdrawal or an explicit stale warning",
    async (status) => {
      let runReads = 0;
      fetchMock.mockImplementation(async (path: string) => {
        if (path === "/projects/project-a/runs/run-a") {
          if (++runReads > 1) throw Object.assign(new Error("Synthetic polling failure"), { status });
          return { ...run, status: "INGESTING" };
        }
        return normal(path);
      });
      renderRun();
      await screen.findByRole("heading", { name: run.name });
      await waitFor(() => expect(pollOptions.current?.enabled).toBe(true));
      let failure: unknown = null;
      await act(async () => {
        try {
          await pollOptions.current!.run(new AbortController().signal);
        } catch (error) {
          failure = error;
        }
      });
      if (status === 403) {
        expect(screen.queryByRole("heading", { name: run.name })).not.toBeInTheDocument();
        expect(screen.getByRole("heading", { name: "Run details unavailable" })).toBeInTheDocument();
        expect(pollOptions.current?.enabled).toBe(false);
        expect(failure).toBeNull();
      } else {
        expect(screen.getByRole("heading", { name: run.name })).toBeInTheDocument();
        expect(
          screen.getByText(/Live run refresh is delayed; showing the last confirmed state/),
        ).toBeInTheDocument();
        expect(pollOptions.current?.enabled).toBe(true);
        expect(failure).toBeInstanceOf(Error);
      }
    },
  );
  it("retains the current run and baseline selector when only the chosen baseline is missing", async () => {
    window.history.replaceState(null, "", "/?baselineRun=99999999-9999-4999-8999-999999999999");
    fetchMock.mockImplementation(async (path: string) => {
      const u = new URL(path, "http://fixture.invalid");
      if (
        u.pathname.endsWith("/diff") &&
        u.searchParams.get("baseline_run_id") === "99999999-9999-4999-8999-999999999999"
      )
        throw Object.assign(new Error("Chosen baseline run not found"), { status: 404 });
      return normal(path);
    });
    renderRun("?view=diff&baselineRun=99999999-9999-4999-8999-999999999999");
    expect(await screen.findByText(/Chosen baseline run not found/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: run.name })).toBeInTheDocument();
    const selector = screen.getByRole("combobox", { name: /Baseline run/ });
    expect(
      fetchMock.mock.calls.filter(([path]) => path === "/projects/project-a/runs/run-a"),
    ).toHaveLength(2);
    expect(selector).toBeEnabled();
    expect(selector).toHaveValue("99999999-9999-4999-8999-999999999999");
    expect(screen.getByRole("button", { name: "Start scalable resource comparison" })).toBeDisabled();
    fireEvent.change(selector, { target: { value: "" } });
    await waitFor(() =>
      expect(
        fetchMock.mock.calls.some(([path]) => {
          const u = new URL(String(path), "http://fixture.invalid");
          return u.pathname.endsWith("/diff") && !u.searchParams.has("baseline_run_id");
        }),
      ).toBe(true),
    );
    await waitFor(() =>
      expect(screen.queryByText("Chosen baseline run not found")).not.toBeInTheDocument(),
    );
    expect(screen.getByRole("heading", { name: run.name })).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Start scalable resource comparison" })).toBeEnabled(),
    );
  });

  it.each([401, 403, 404])(
    "withdraws on canonical current-run%d after an ambiguous explicit-baseline404",
    async (status) => {
      window.history.replaceState(null, "", "/?baselineRun=99999999-9999-4999-8999-999999999999");
      let runReads = 0;
      fetchMock.mockImplementation(async (path: string) => {
        if (path === "/projects/project-a/runs/run-a" && ++runReads > 1)
          throw Object.assign(new Error("Canonical current run unavailable"), { status });
        if (new URL(path, "http://fixture.invalid").pathname.endsWith("/diff"))
          throw Object.assign(new Error("Run reference not found"), { status: 404 });
        return normal(path);
      });
      renderRun("?view=diff&baselineRun=99999999-9999-4999-8999-999999999999");
      expect(
        await screen.findByRole("heading", { name: "Run details unavailable" }),
      ).toBeInTheDocument();
      expect(screen.queryByRole("heading", { name: run.name })).not.toBeInTheDocument();
      expect(runReads).toBe(2);
    },
  );

  it("withdraws diff404 without an explicit baseline without guessing a missing optional reference", async () => {
    fetchMock.mockImplementation(async (path: string) => {
      if (new URL(path, "http://fixture.invalid").pathname.endsWith("/diff"))
        throw Object.assign(new Error("Current run missing"), { status: 404 });
      return normal(path);
    });
    renderRun("?view=diff");
    expect(await screen.findByRole("heading", { name: "Run details unavailable" })).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.filter(([path]) => path === "/projects/project-a/runs/run-a"),
    ).toHaveLength(1);
  });

  it("ignores a canonical proof completion after leaving its run scope", async () => {
    window.history.replaceState(null, "", "/?baselineRun=99999999-9999-4999-8999-999999999999");
    const proof = deferred();
    let runReads = 0;
    let proofSignal: AbortSignal | undefined;
    fetchMock.mockImplementation((path: string, init?: RequestInit) => {
      if (path === "/projects/project-a/runs/run-a" && ++runReads > 1) {
        proofSignal = init?.signal || undefined;
        return proof.promise;
      }
      if (
        path.includes("/projects/project-a/") &&
        new URL(path, "http://fixture.invalid").pathname.endsWith("/diff")
      )
        return Promise.reject(Object.assign(new Error("Run reference missing"), { status: 404 }));
      return Promise.resolve(normal(path));
    });
    renderRun("?view=diff&baselineRun=99999999-9999-4999-8999-999999999999");
    await waitFor(() => expect(runReads).toBe(2));
    fireEvent.click(screen.getByRole("button", { name: "Different run" }));
    expect(await screen.findByRole("heading", { name: "Current synthetic run B" })).toBeInTheDocument();
    expect(proofSignal?.aborted).toBe(true);
    await act(async () => proof.resolve(run));
    expect(screen.getByRole("heading", { name: "Current synthetic run B" })).toBeInTheDocument();
  });

  it("keeps explicit uncertainty and disables creation when canonical proof fails transiently", async () => {
    window.history.replaceState(null, "", "/?baselineRun=99999999-9999-4999-8999-999999999999");
    let runReads = 0;
    fetchMock.mockImplementation(async (path: string) => {
      if (path === "/projects/project-a/runs/run-a" && ++runReads > 1)
        throw Object.assign(new Error("Canonical read temporarily unavailable"), { status: 503 });
      if (new URL(path, "http://fixture.invalid").pathname.endsWith("/diff"))
        throw Object.assign(new Error("Run reference missing"), { status: 404 });
      return normal(path);
    });
    renderRun("?view=diff&baselineRun=99999999-9999-4999-8999-999999999999");
    expect(await screen.findByText(/current run could not be reconfirmed/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: run.name })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Start scalable resource comparison" })).toBeDisabled();
    expect(runReads).toBe(2);
  });
});
