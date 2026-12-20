import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { markSessionAnonymous, markSessionAuthenticated, type SessionUser } from "@/lib/auth";
import { DashboardWorkspaceProvider, useDashboardWorkspace } from "@/lib/dashboard-workspace";

const { apiFetchMock } = vi.hoisted(() => ({ apiFetchMock: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiFetch: apiFetchMock }));
const user: SessionUser = { id: "reader-a", email: "reader@example.test", is_active: true, is_sysadmin: true, is_approved: true, approved_at: null, approved_by_user_id: null, ui_theme: "system" };
function View() { const workspace = useDashboardWorkspace(); return <><output>{workspace.projectsReady ? `${workspace.selectedProjectName}:${workspace.canCreateProject}` : "loading"}</output><output aria-label="Presented workspace">{JSON.stringify({ projects: workspace.projects, selected: workspace.selectedProject, canCreate: workspace.canCreateProject })}</output></>; }

describe("dashboard workspace identity", () => {
  afterEach(() => { markSessionAnonymous(); apiFetchMock.mockReset(); });
  it("reuses the confirmed identity, reads current projects and discards an earlier identity's completion", async () => {
    markSessionAuthenticated(user);
    apiFetchMock.mockResolvedValueOnce([{ id: "project-a", name: "Project A" }]);
    render(<MemoryRouter initialEntries={["/projects"]}><DashboardWorkspaceProvider><View /></DashboardWorkspaceProvider></MemoryRouter>);
    expect(await screen.findByText("Project A:true")).toBeInTheDocument();
    expect(apiFetchMock.mock.calls.map(([path]) => path)).toEqual(["/projects"]);
    let finish!: (value: unknown) => void;
    apiFetchMock.mockReturnValueOnce(new Promise((resolve) => { finish = resolve; }));
    await act(async () => markSessionAuthenticated({ ...user, is_sysadmin: false }));
    await waitFor(() => expect(apiFetchMock).toHaveBeenCalledTimes(2));
    expect(screen.getByLabelText("Presented workspace")).toHaveTextContent('{"projects":[],"selected":"","canCreate":false}');
    let confirmNewIdentity!: (value: unknown) => void;
    apiFetchMock.mockReturnValueOnce(new Promise((resolve) => { confirmNewIdentity = resolve; }));
    await act(async () => { markSessionAnonymous(); markSessionAuthenticated({ ...user, id: "reader-b", is_sysadmin: false }); });
    expect(screen.getByLabelText("Presented workspace")).toHaveTextContent('{"projects":[],"selected":"","canCreate":false}');
    await act(async () => confirmNewIdentity([{ id: "project-b", name: "Project B" }]));
    expect(await screen.findByText("Project B:false")).toBeInTheDocument();
    await act(async () => finish([{ id: "project-a", name: "Stale Project A" }]));
    expect(screen.getByText("Project B:false")).toBeInTheDocument();
    expect(apiFetchMock.mock.calls[1][1].signal.aborted).toBe(true);
    expect(apiFetchMock.mock.calls.every(([path]) => path === "/projects")).toBe(true);
  });
});
