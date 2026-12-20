import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ProjectsPage } from "@/pages/projects-page";

const { apiFetchMock } = vi.hoisted(() => ({ apiFetchMock: vi.fn() }));

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, reject, resolve };
}

function runRecord(id: string, name: string, status: string) {
  return {
    id,
    name,
    description: null,
    status,
    created_at: "2026-08-31T12:00:00Z",
    artifact_size: 1024,
    ingest_progress: {},
    summary: { endpoints: 1, resources: 1, items: 1, errors: 0 },
    collection_context: null,
  };
}

function projectStats(overrides: Record<string, unknown> = {}) {
  return {
    runs_total: 1,
    runs_complete: 1,
    runs_ingesting: 0,
    scope_runs: 1,
    endpoints: 1,
    shares: 1,
    items: 1,
    files: 1,
    directories: 0,
    file_types: 1,
    unique_hosts: 1,
    latest_run_at: "2026-08-31T12:00:00Z",
    ...overrides,
  };
}

vi.mock("@/lib/api", () => ({ apiFetch: apiFetchMock }));
vi.mock("@/lib/dashboard-workspace", () => ({
  useDashboardWorkspace: () => ({
    canCreateProject: true,
    projectCount: 1,
    projectLoadError: null,
    projectsReady: true,
    selectedProject: "project-1",
    selectedProjectName: "Project One",
  }),
}));

describe("ProjectsPage overview evidence", () => {
  beforeEach(() => {
    apiFetchMock.mockReset();
    apiFetchMock.mockImplementation(async (path: string) => {
      if (path === "/projects/project-1/inventory/stats") throw new Error("metrics service timed out");
      if (path === "/projects/project-1/inventory/extensions?limit=8") return { items: [{ ext: ".docx", count: 3 }] };
      if (path === "/projects/project-1/runs?limit=1") return { items: [] };
      if (path === "/projects/project-1/runs?limit=50") return { items: [], next_cursor: null };
      if (path === "/projects/project-1/my-role") return { role: "admin" };
      throw new Error(`Unexpected request: ${path}`);
    });
  });

  it("changes the run page and search without reloading unchanged project insights", async () => {
    apiFetchMock.mockImplementation(async (path: string) => {
      if (path.endsWith("/inventory/stats")) return projectStats();
      if (path.includes("/inventory/extensions?")) return { items: [] };
      if (path.endsWith("/my-role")) return { role: "viewer" };
      if (path.endsWith("/runs?limit=1")) return { items: [] };
      if (path.includes("/runs?limit=50")) return { items: [runRecord("run-a", "Completed collection", "COMPLETE")], next_cursor: path.includes("cursor=") ? null : "second-page" };
      throw new Error(`Unexpected request: ${path}`);
    });
    render(<MemoryRouter initialEntries={["/projects/project-1"]}><Routes><Route path="/projects/:projectId" element={<ProjectsPage />} /></Routes></MemoryRouter>);
    await screen.findByRole("heading", { name: "Completed collection" });
    await waitFor(() => expect(screen.getByRole("button", { name: "Next" })).toBeEnabled());
    const insightRequests = () => apiFetchMock.mock.calls.filter(([path]) => path.includes("/inventory/") || path.endsWith("/runs?limit=1"));
    expect(insightRequests()).toHaveLength(3);
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(apiFetchMock.mock.calls.some(([path]) => path.includes("cursor=second-page"))).toBe(true));
    fireEvent.change(screen.getByPlaceholderText("Name or note"), { target: { value: "changed search" } });
    await waitFor(() => expect(apiFetchMock.mock.calls.some(([path]) => path.includes("q=changed+search"))).toBe(true));
    expect(insightRequests()).toHaveLength(3);
  });

  it.each([
    { name: "connection-only", summary: { errors: 65_536, actionable_issues: 0, connection_observations: 65_536 }, issues: 0, connections: 65_536 },
    { name: "mixed", summary: { errors: 65_538, actionable_issues: 2, connection_observations: 65_536 }, issues: 2, connections: 65_536 },
    { name: "legacy", summary: { errors: 4 }, issues: 4, connections: 0 },
  ])("separates attention and connection counts for a $name run", async ({ name, summary, issues, connections }) => {
    const run = { ...runRecord("run-diagnostics", `${name} run`, "COMPLETE"), summary: { endpoints: 1, resources: 1, items: 1, ...summary } };
    apiFetchMock.mockImplementation(async (path: string) => {
      if (path === "/projects/project-1/inventory/stats") return projectStats();
      if (path === "/projects/project-1/inventory/extensions?limit=8") return { items: [] };
      if (path === "/projects/project-1/runs?limit=1") return { items: [] };
      if (path === "/projects/project-1/runs?limit=50") return { items: [run], next_cursor: null };
      if (path === "/projects/project-1/my-role") return { role: "admin" };
      throw new Error(`Unexpected request: ${path}`);
    });

    render(<MemoryRouter initialEntries={["/projects/project-1"]}><Routes><Route path="/projects/:projectId" element={<ProjectsPage />} /></Routes></MemoryRouter>);

    const card = (await screen.findByRole("heading", { name: `${name} run` })).closest("article") as HTMLElement;
    const cardView = within(card);
    const issueMetric = cardView.getAllByText("Collection issues", { selector: "p" }).find((node) => node.parentElement?.textContent === `Collection issues${issues.toLocaleString()}`);
    expect(issueMetric).toBeDefined();
    expect(within(cardView.getByText("Connection observations", { selector: "p" }).parentElement as HTMLElement).getByText(connections.toLocaleString())).toBeInTheDocument();
    expect(cardView.queryByText("Errors", { selector: "p" })).not.toBeInTheDocument();
    if (issues > 0) {
      expect(cardView.getByText(`${issues} warning or error records need review.`)).toBeInTheDocument();
      expect(cardView.getByRole("link", { name: "Review Collection Issues" })).toHaveAttribute("href", "/projects/project-1/runs/run-diagnostics?view=issues&category=issue");
    } else {
      expect(cardView.queryByRole("link", { name: "Review Collection Issues" })).not.toBeInTheDocument();
      expect(cardView.queryByText(/need review/)).not.toBeInTheDocument();
    }
    if (connections > 0) {
      expect(cardView.getByRole("link", { name: "View connection observations" })).toHaveAttribute("href", "/projects/project-1/runs/run-diagnostics?view=issues&category=connection_observation");
      expect(cardView.getByText(/Older SMB timeout records may include sign-in timeouts/)).toBeInTheDocument();
    } else {
      expect(cardView.queryByRole("link", { name: "View connection observations" })).not.toBeInTheDocument();
    }
  });

  it("keeps successful insight panels usable and never turns a failed metric request into zero", async () => {
    render(
      <MemoryRouter initialEntries={["/projects/project-1"]}>
        <Routes>
          <Route path="/projects/:projectId" element={<ProjectsPage />} />
        </Routes>
      </MemoryRouter>,
    );

    const runsLabel = await screen.findByText("Runs", { selector: "p" });
    const runsTile = runsLabel.closest("div");
    expect(runsTile).not.toBeNull();
    await waitFor(() => expect(within(runsTile as HTMLElement).getAllByText("Unavailable").length).toBeGreaterThan(0));
    expect(within(runsTile as HTMLElement).queryByText(/^0$/)).not.toBeInTheDocument();

    expect(await screen.findByText(/metrics service timed out/)).toBeInTheDocument();
    expect(screen.getByText(".docx (3)")).toBeInTheDocument();
    expect(screen.getByText("No runs yet")).toBeInTheDocument();
  });

  it("uses independently confirmed latest-run evidence when aggregate metrics are unavailable", async () => {
    const activeRun = runRecord("run-active", "Active collection", "INGESTING");
    apiFetchMock.mockImplementation(async (path: string) => {
      if (path === "/projects/project-1/inventory/stats") throw new Error("metrics service timed out");
      if (path === "/projects/project-1/inventory/extensions?limit=8") return { items: [] };
      if (path === "/projects/project-1/runs?limit=1") return { items: [activeRun] };
      if (path === "/projects/project-1/runs?limit=50") return { items: [activeRun], next_cursor: null };
      if (path === "/projects/project-1/my-role") return { role: "admin" };
      throw new Error(`Unexpected request: ${path}`);
    });

    render(
      <MemoryRouter initialEntries={["/projects/project-1"]}>
        <Routes>
          <Route path="/projects/:projectId" element={<ProjectsPage />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByText("Monitor the active ingest")).toBeInTheDocument();
    expect(screen.getByText("At least one active ingest · total unavailable")).toBeInTheDocument();
    expect(screen.getAllByText("Active collection")).toHaveLength(2);
  });

  it("does not present an over-broad aggregate scope as zero or an empty file-type fact", async () => {
    apiFetchMock.mockImplementation(async (path: string) => {
      if (path === "/projects/project-1/inventory/stats") {
        return projectStats({
          items: null,
          files: null,
          directories: null,
          file_types: null,
          coverage: {
            state: "unavailable",
            missing_aggregate_runs: 0,
            ingesting_runs: 0,
            counts_available: false,
            extensions_complete: false,
            reason_codes: ["aggregate_scope_run_limit_exceeded"],
          },
        });
      }
      if (path === "/projects/project-1/inventory/extensions?limit=8") {
        return { items: [], counts_are_lower_bounds: true };
      }
      if (path === "/projects/project-1/runs?limit=1") return { items: [] };
      if (path === "/projects/project-1/runs?limit=50") return { items: [], next_cursor: null };
      if (path === "/projects/project-1/my-role") return { role: "admin" };
      throw new Error(`Unexpected request: ${path}`);
    });

    render(
      <MemoryRouter initialEntries={["/projects/project-1"]}>
        <Routes>
          <Route path="/projects/:projectId" element={<ProjectsPage />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByText(/bounded legacy\/active-run fallback was exceeded/i)).toBeInTheDocument();
    expect(screen.getByText(/File-type totals are unavailable for this broad run scope/i)).toBeInTheDocument();
    expect(screen.queryByText(/No file types were present/i)).not.toBeInTheDocument();
  });

  it("does not let a post-delete request from an old filter replace the current run page", async () => {
    const deletion = deferred<unknown>();
    const initialRun = runRecord("run-initial", "Initial run", "COMPLETE");
    const filteredRun = runRecord("run-filtered", "Filtered run", "FAILED");
    let unfilteredListCalls = 0;
    let deleteCalls = 0;

    apiFetchMock.mockImplementation(async (path: string, init?: RequestInit) => {
      if (init?.method === "DELETE" && path === "/projects/project-1/runs/run-initial") {
        deleteCalls += 1;
        return deletion.promise;
      }
      if (path === "/projects/project-1/runs?limit=50") {
        unfilteredListCalls += 1;
        return { items: [initialRun], next_cursor: null };
      }
      if (path === "/projects/project-1/runs?limit=50&status=FAILED") return { items: [filteredRun], next_cursor: null };
      if (path === "/projects/project-1/runs?limit=1") return { items: [] };
      if (path === "/projects/project-1/inventory/stats") return projectStats();
      if (path === "/projects/project-1/inventory/extensions?limit=8") return { items: [] };
      if (path === "/projects/project-1/my-role") return { role: "admin" };
      throw new Error(`Unexpected request: ${path}`);
    });

    render(
      <MemoryRouter initialEntries={["/projects/project-1"]}>
        <Routes>
          <Route path="/projects/:projectId" element={<ProjectsPage />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByText("Initial run")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    const confirmDelete = screen.getByRole("button", { name: "Delete run" });
    fireEvent.click(confirmDelete);
    fireEvent.click(confirmDelete);
    expect(confirmDelete).toBeDisabled();
    expect(deleteCalls).toBe(1);
    fireEvent.change(screen.getByRole("combobox", { name: "Status" }), { target: { value: "FAILED" } });
    expect(await screen.findByText("Filtered run")).toBeInTheDocument();

    await act(async () => {
      deletion.resolve(null);
      await deletion.promise;
    });

    await waitFor(() => expect(screen.getByText("Run run-initial deleted.")).toBeInTheDocument());
    expect(unfilteredListCalls).toBe(1);
    expect(screen.getByText("Filtered run")).toBeInTheDocument();
  });

  it("reports a post-delete refresh failure without claiming the delete failed", async () => {
    const initialRun = runRecord("run-delete", "Delete then refresh", "COMPLETE");
    let listCalls = 0;
    let latestRunCalls = 0;

    apiFetchMock.mockImplementation(async (path: string, init?: RequestInit) => {
      if (init?.method === "DELETE" && path === "/projects/project-1/runs/run-delete") return null;
      if (path === "/projects/project-1/runs?limit=50") {
        listCalls += 1;
        if (listCalls === 1) return { items: [initialRun], next_cursor: null };
        throw new Error("run list service unavailable");
      }
      if (path === "/projects/project-1/runs?limit=1") {
        latestRunCalls += 1;
        return { items: latestRunCalls === 1 ? [initialRun] : [] };
      }
      if (path === "/projects/project-1/inventory/stats") return projectStats();
      if (path === "/projects/project-1/inventory/extensions?limit=8") return { items: [] };
      if (path === "/projects/project-1/my-role") return { role: "admin" };
      throw new Error(`Unexpected request: ${path}`);
    });

    render(
      <MemoryRouter initialEntries={["/projects/project-1"]}>
        <Routes>
          <Route path="/projects/:projectId" element={<ProjectsPage />} />
        </Routes>
      </MemoryRouter>,
    );

    expect((await screen.findAllByText("Delete then refresh")).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete run" }));

    expect(await screen.findByText("Run run-delete deleted.")).toBeInTheDocument();
    expect(await screen.findByText(/was deleted, but project data could not be refreshed.*run list service unavailable/)).toBeInTheDocument();
    expect(screen.queryByText(/could not be deleted/)).not.toBeInTheDocument();
  });
});
