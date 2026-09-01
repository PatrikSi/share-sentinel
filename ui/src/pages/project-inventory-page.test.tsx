import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ProjectInventoryPage } from "@/pages/project-inventory-page";

const { apiFetchMock } = vi.hoisted(() => ({ apiFetchMock: vi.fn() }));

vi.mock("@/lib/api", () => ({ apiFetch: apiFetchMock }));

describe("ProjectInventoryPage saved-view permissions", () => {
  beforeEach(() => {
    apiFetchMock.mockReset();
    Object.defineProperty(HTMLElement.prototype, "scrollTo", {
      configurable: true,
      value: vi.fn(),
    });
    apiFetchMock.mockImplementation(async (path: string) => {
      if (path === "/projects/project-1/my-role") return { role: "viewer" };
      if (path === "/projects/project-1") return { id: "project-1", name: "Project One" };
      if (path === "/projects/project-1/runs?limit=200") return { items: [], next_cursor: null };
      if (path === "/projects/project-1/inventory/stats") return { runs_ingesting: 0 };
      if (path === "/projects/project-1/inventory/extensions?limit=100") {
        return { items: [], counts_are_lower_bounds: false };
      }
      if (path === "/projects/project-1/inventory/investigations") {
        return {
          items: [
            {
              id: "view-1",
              name: "Finance review",
              description: "Shared by the operations team",
              target_tab: "items",
              query_text: "ext:.xlsx",
              definition: {},
              updated_at: "2026-09-01T00:00:00Z",
            },
          ],
          truncated: false,
          max_items: 200,
        };
      }
      if (path.startsWith("/projects/project-1/inventory/items?")) {
        return { items: [], next_cursor: null };
      }
      throw new Error(`Unexpected request: ${path}`);
    });
  });

  it("keeps shared views openable but hides every mutation for project viewers", async () => {
    render(
      <MemoryRouter initialEntries={["/projects/project-1/inventory"]}>
        <Routes>
          <Route path="/projects/:projectId/inventory" element={<ProjectInventoryPage />} />
        </Routes>
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole("button", { name: /Saved views/ }));

    expect(await screen.findByRole("button", { name: "Open" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Save view|Update view/ })).not.toBeInTheDocument();
    expect(screen.getByText(/only project operators and administrators can save, update, or delete/i)).toBeInTheDocument();
  });

  it("keeps mutations disabled and offers retry when the authoritative saved-view list fails", async () => {
    apiFetchMock.mockImplementation(async (path: string) => {
      if (path === "/projects/project-1/my-role") return { role: "operator" };
      if (path === "/projects/project-1") return { id: "project-1", name: "Project One" };
      if (path === "/projects/project-1/runs?limit=200") return { items: [], next_cursor: null };
      if (path === "/projects/project-1/inventory/stats") return { runs_ingesting: 0 };
      if (path === "/projects/project-1/inventory/extensions?limit=100") {
        return { items: [], counts_are_lower_bounds: false };
      }
      if (path === "/projects/project-1/inventory/investigations") {
        throw new Error("Saved-view service timed out");
      }
      if (path.startsWith("/projects/project-1/inventory/items?")) {
        return { items: [], next_cursor: null };
      }
      throw new Error(`Unexpected request: ${path}`);
    });

    render(
      <MemoryRouter initialEntries={["/projects/project-1/inventory"]}>
        <Routes>
          <Route path="/projects/:projectId/inventory" element={<ProjectInventoryPage />} />
        </Routes>
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole("button", { name: /Saved views/ }));

    expect(await screen.findByText("Shared views unavailable")).toBeInTheDocument();
    expect(screen.getByText(/No saved-view changes will be sent/i)).toBeInTheDocument();
    expect(screen.queryByText("No saved views yet.")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Save view|Update view/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Retry shared views" })).toBeInTheDocument();
  });

  it("shows oversized legacy definitions explicitly and prevents opening them", async () => {
    apiFetchMock.mockImplementation(async (path: string) => {
      if (path === "/projects/project-1/my-role") return { role: "viewer" };
      if (path === "/projects/project-1") return { id: "project-1", name: "Project One" };
      if (path === "/projects/project-1/runs?limit=200") return { items: [], next_cursor: null };
      if (path === "/projects/project-1/inventory/stats") return { runs_ingesting: 0 };
      if (path === "/projects/project-1/inventory/extensions?limit=100") {
        return { items: [], counts_are_lower_bounds: false };
      }
      if (path === "/projects/project-1/inventory/investigations") {
        return {
          items: [{
            id: "legacy-view",
            name: "Legacy oversized view",
            description: null,
            target_tab: "items",
            query_text: "",
            definition: null,
            definition_available: false,
            definition_unavailable_reason: "legacy_definition_too_large",
            updated_at: "2026-09-01T00:00:00Z",
          }],
          truncated: false,
          max_items: 200,
        };
      }
      if (path.startsWith("/projects/project-1/inventory/items?")) {
        return { items: [], next_cursor: null };
      }
      throw new Error(`Unexpected request: ${path}`);
    });

    render(
      <MemoryRouter initialEntries={["/projects/project-1/inventory"]}>
        <Routes>
          <Route path="/projects/:projectId/inventory" element={<ProjectInventoryPage />} />
        </Routes>
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole("button", { name: /Saved views/ }));

    expect(await screen.findByText(/Definition unavailable:/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Open" })).toBeDisabled();
  });

  it("preserves an operator draft and requires list reload after a stale update", async () => {
    apiFetchMock.mockImplementation(async (path: string, options?: { method?: string }) => {
      if (path === "/projects/project-1/my-role") return { role: "operator" };
      if (path === "/projects/project-1") return { id: "project-1", name: "Project One" };
      if (path === "/projects/project-1/runs?limit=200") return { items: [], next_cursor: null };
      if (path === "/projects/project-1/inventory/stats") return { runs_ingesting: 0 };
      if (path === "/projects/project-1/inventory/extensions?limit=100") {
        return { items: [], counts_are_lower_bounds: false };
      }
      if (path === "/projects/project-1/inventory/investigations") {
        return {
          items: [{
            id: "view-1",
            name: "Finance review",
            description: "Original notes",
            target_tab: "items",
            query_text: "ext:.xlsx",
            definition: {},
            definition_available: true,
            updated_at: "2026-09-01T00:00:00Z",
          }],
          truncated: false,
          max_items: 200,
        };
      }
      if (path === "/projects/project-1/inventory/investigations/view-1" && options?.method === "PATCH") {
        throw new Error("This saved view changed after it was loaded");
      }
      if (path.startsWith("/projects/project-1/inventory/items?")) {
        return { items: [], next_cursor: null };
      }
      throw new Error(`Unexpected request: ${path}`);
    });

    render(
      <MemoryRouter initialEntries={["/projects/project-1/inventory"]}>
        <Routes>
          <Route path="/projects/:projectId/inventory" element={<ProjectInventoryPage />} />
        </Routes>
      </MemoryRouter>,
    );

    fireEvent.click(await screen.findByRole("button", { name: /Saved views/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Open" }));
    fireEvent.click(screen.getByRole("button", { name: /Saved views/ }));
    fireEvent.change(await screen.findByLabelText("Notes"), { target: { value: "My unsaved draft" } });
    fireEvent.click(screen.getByRole("button", { name: "Update view" }));

    expect((await screen.findAllByText(/Your draft is preserved/i)).length).toBeGreaterThan(0);
    const updateCall = apiFetchMock.mock.calls.find(
      ([path, options]) => path === "/projects/project-1/inventory/investigations/view-1" && options?.method === "PATCH",
    );
    expect(JSON.parse(updateCall?.[1]?.body as string)).toMatchObject({
      expected_updated_at: "2026-09-01T00:00:00Z",
      description: "My unsaved draft",
    });
    fireEvent.click(screen.getByRole("button", { name: "Retry shared views" }));
    expect(await screen.findByDisplayValue("My unsaved draft")).toBeInTheDocument();
  });
});
