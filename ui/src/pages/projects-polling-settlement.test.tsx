import { act, cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { markSessionAnonymous, markSessionAuthenticated, type SessionUser } from "@/lib/auth";
import { ProjectsPage } from "@/pages/projects-page";

const { apiFetchMock } = vi.hoisted(() => ({ apiFetchMock: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiFetch: apiFetchMock }));
vi.mock("@/lib/dashboard-workspace", () => ({ useDashboardWorkspace: () => ({ canCreateProject: false, projectCount: 1, projectLoadError: null, projectsReady: true, selectedProject: "project-a", selectedProjectName: "Project A" }) }));
const user: SessionUser = { id: "reader", email: "reader@example.test", is_active: true, is_sysadmin: false, is_approved: true, approved_at: null, approved_by_user_id: null, ui_theme: "system" };

afterEach(() => { cleanup(); markSessionAnonymous(); vi.useRealTimers(); vi.restoreAllMocks(); });
describe("dashboard polling settlement", () => {
  it("starts its retry delay only after slow insights settle despite a fast list failure", async () => {
    vi.useFakeTimers();
    vi.spyOn(Math, "random").mockReturnValue(0.5);
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    markSessionAuthenticated(user);
    let phase: "initial" | "failure" | "complete" = "initial";
    let finishMetrics!: (value: unknown) => void;
    const metrics = new Promise((resolve) => { finishMetrics = resolve; });
    const run = { id: "run-a", name: "Active collection", status: "INGESTING", created_at: "2026-12-20T12:00:00Z", ingest_progress: {}, summary: { endpoints: 0, resources: 0, items: 0, errors: 0 } };
    const stats = () => ({ runs_total: 1, runs_ingesting: phase === "complete" ? 0 : 1, runs_complete: 0 });
    apiFetchMock.mockImplementation(async (path: string) => {
      if (path.endsWith("/inventory/stats")) return phase === "failure" ? metrics : stats();
      if (path.includes("/inventory/extensions?")) return { items: [] };
      if (path.endsWith("/runs?limit=1")) return { items: [{ ...run, status: phase === "complete" ? "COMPLETE" : "INGESTING" }] };
      if (path.includes("/runs?limit=50")) {
        if (phase === "failure") throw new Error("List unavailable");
        return { items: [{ ...run, status: phase === "complete" ? "COMPLETE" : "INGESTING" }], next_cursor: null };
      }
      if (path.endsWith("/my-role")) return { role: "viewer" };
      throw new Error(`Unexpected request ${path}`);
    });
    render(<MemoryRouter initialEntries={["/projects"]}><ProjectsPage /></MemoryRouter>);
    await act(async () => undefined);
    expect(screen.getByRole("heading", { name: run.name })).toBeInTheDocument();
    const listCount = () => apiFetchMock.mock.calls.filter(([path]) => path.includes("/runs?limit=50")).length;
    expect(listCount()).toBe(1);
    phase = "failure";
    await act(async () => { await vi.advanceTimersByTimeAsync(4000); });
    expect(listCount()).toBe(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(listCount()).toBe(2);
    await act(async () => { finishMetrics(stats()); });
    expect(screen.getByText(/Live refresh is delayed/)).toBeInTheDocument();
    await act(async () => { await vi.advanceTimersByTimeAsync(7999); });
    expect(listCount()).toBe(2);
    phase = "complete";
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(listCount()).toBe(3);
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    expect(listCount()).toBe(3);
  });
});
