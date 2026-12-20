import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { ProjectsPage } from "@/pages/projects-page";

const { apiFetchMock, poll } = vi.hoisted(() => ({ apiFetchMock: vi.fn(), poll: { current: null as null | { enabled: boolean; run: (signal: AbortSignal) => Promise<void> } } }));
vi.mock("@/lib/api", () => ({ apiFetch: apiFetchMock }));
vi.mock("@/lib/use-settled-polling", () => ({ useSettledPolling: (options: typeof poll.current) => { poll.current = options; } }));
vi.mock("@/lib/dashboard-workspace", () => ({ useDashboardWorkspace: () => ({ canCreateProject: false, projectCount: 1, projectLoadError: null, projectsReady: true, selectedProject: "project-a", selectedProjectName: "Project A" }) }));

describe("dashboard active work", () => {
  it("keeps insights polling when list filters omit the active run, backs off failures and stops at completion", async () => {
    let active = true;
    let metricsFail = false;
    const run = { id: "run-a", name: "Completed filtered run", status: "COMPLETE", created_at: "2026-12-20T12:00:00Z", ingest_progress: {}, summary: { endpoints: 0, resources: 0, items: 0, errors: 0 } };
    apiFetchMock.mockImplementation(async (path: string) => {
      if (path.endsWith("/inventory/stats")) {
        if (metricsFail) throw new Error("Metrics unavailable");
        return { runs_total: 1, runs_ingesting: active ? 1 : 0, runs_complete: 1 };
      }
      if (path.includes("/inventory/extensions?")) return { items: [] };
      if (path.endsWith("/runs?limit=1")) return { items: [{ ...run, status: active ? "INGESTING" : "COMPLETE" }] };
      if (path.includes("/runs?limit=50")) return { items: [run], next_cursor: null };
      if (path.endsWith("/my-role")) return { role: "viewer" };
      throw new Error(`Unexpected request ${path}`);
    });
    render(<MemoryRouter initialEntries={["/projects?status=COMPLETE"]}><ProjectsPage /></MemoryRouter>);
    await screen.findByRole("heading", { name: run.name });
    await waitFor(() => expect(poll.current?.enabled).toBe(true));
    metricsFail = true;
    await act(async () => { await expect(poll.current!.run(new AbortController().signal)).rejects.toThrow("Metrics unavailable"); });
    expect(await screen.findByText(/Live refresh is delayed/)).toBeInTheDocument();
    active = false;
    metricsFail = false;
    await act(async () => poll.current!.run(new AbortController().signal));
    await waitFor(() => expect(poll.current?.enabled).toBe(false));
  });
});
