import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { markSessionAuthenticated, type SessionUser } from "@/lib/auth";
import { ProjectInventoryPage } from "@/pages/project-inventory-page";

const { apiFetchMock } = vi.hoisted(() => ({ apiFetchMock: vi.fn() }));

vi.mock("@/lib/api", () => ({ apiFetch: apiFetchMock }));

const signedInUser: SessionUser = {
  id: "synthetic-user", email: "synthetic@example.test", is_active: true, is_sysadmin: false,
  is_approved: true, approved_at: null, approved_by_user_id: null, ui_theme: "dark",
};
beforeEach(() => markSessionAuthenticated(signedInUser));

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

function pendingValue<T>() {
  let resolve!: (value: T) => void, reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
function inventoryRow(name: string) {
  return { id: 1, run_id: "run-a", run_name: "Run A", endpoint_key: "synthetic-host:445", hostname: "Synthetic Host", ip: "198.18.0.1", resource_name: "Synthetic Share", access_level: "readable", access_capabilities: null, share_type: "smb", resource_type: "smb_share", provider: "smb", path: "/" + name, name, is_dir: false, size_bytes: 10 };
}
function resourceRow(name: string) {
  return { id: 2, run_id: "run-a", run_name: "Run A", endpoint_key: "synthetic-host:445", hostname: "Synthetic Host", name, remark: null, access_level: "readable", access_capabilities: null, share_type: "smb", provider: "smb", resource_type: "smb_share", item_count: 1 };
}
function contextResponse(path: string) {
  if (path.endsWith("/my-role")) return { role: "operator" };
  if (/^\/projects\/[^/?]+$/.test(path)) return { id: path.split("/")[2], name: "Synthetic Project" };
  if (path.includes("/runs?limit=200")) return { items: [{ id: "run-a", name: "Run A", status: "COMPLETE", created_at: "2026-12-20T00:00:00Z" }], next_cursor: null };
  if (path.endsWith("/inventory/stats")) return { runs_ingesting: 0 };
  if (path.includes("/inventory/extensions?")) return { items: [{ ext: ".txt", count: 8 }], counts_are_lower_bounds: false };
  if (path.endsWith("/inventory/investigations")) return { items: [], truncated: false, max_items: 200 };
  throw new Error("Unexpected synthetic request: " + path);
}
function renderInventory() {
  return render(<MemoryRouter initialEntries={["/projects/project-1/inventory"]}><Routes><Route path="/projects/:projectId/inventory" element={<ProjectInventoryPage />} /></Routes></MemoryRouter>);
}

describe("ProjectInventoryPage listing/security boundaries", () => {
  beforeEach(() => {
    apiFetchMock.mockReset();
    window.history.replaceState({}, "", "/projects/project-1/inventory");
    Object.defineProperty(HTMLElement.prototype, "scrollTo", { configurable: true, value: vi.fn() });
  });

  it.each(["items", "resources", "endpoints"])("defers unused extension facets on direct%s visits and freshly loads them for files", async (tab) => {
    window.history.replaceState({}, "", `/projects/project-1/inventory?tab=${tab}`);
    apiFetchMock.mockImplementation(async (path: string) => {
      if (/\/inventory\/(items|resources|endpoints)\?/.test(path)) return { items: [], next_cursor: null };
      return contextResponse(path);
    });
    renderInventory();
    await waitFor(() => expect(apiFetchMock.mock.calls.some(([path]) => String(path).includes(`/inventory/${tab}?`))).toBe(true));
    await waitFor(() => expect(screen.getByRole("button", { name: "Export CSV" })).toBeEnabled());
    expect(apiFetchMock.mock.calls.filter(([path]) => String(path).includes("/inventory/extensions?"))).toHaveLength(0);
    expect(apiFetchMock).toHaveBeenCalledTimes(6);
    fireEvent.click(screen.getByRole("button", { name: "Files & Folders" }));
    fireEvent.click(screen.getByRole("button", { name: /^Filters(?: \d+)?$/ }));
    await screen.findByText("Common", { exact: true });
    expect(apiFetchMock.mock.calls.filter(([path]) => String(path).includes("/inventory/extensions?"))).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Resources" }));
    fireEvent.click(screen.getByRole("button", { name: "Files & Folders" }));
    await screen.findByText("Common", { exact: true });
    expect(apiFetchMock.mock.calls.filter(([path]) => String(path).includes("/inventory/extensions?"))).toHaveLength(2);
  });

  it("loads facets immediately for URL-guided file filters and revalidates after closing/reopening them", async () => {
    window.history.replaceState({}, "", "/projects/project-1/inventory?ext=.txt");
    apiFetchMock.mockImplementation(async (path: string) => {
      if (path.includes("/inventory/items?")) return { items: [], next_cursor: null };
      return contextResponse(path);
    });
    renderInventory();
    await screen.findByText("Common", { exact: true });
    expect(apiFetchMock.mock.calls.filter(([path]) => String(path).includes("/inventory/extensions?"))).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: /^Filters(?: \d+)?$/ }));
    fireEvent.click(screen.getByRole("button", { name: /^Filters(?: \d+)?$/ }));
    await screen.findByText("Common", { exact: true });
    expect(apiFetchMock.mock.calls.filter(([path]) => String(path).includes("/inventory/extensions?"))).toHaveLength(2);
  });

  it("resets a paged cursor before sending a changed guided query", async () => {
    apiFetchMock.mockImplementation(async (path: string) => {
      if (path.includes("/inventory/items?")) {
        const query = new URL(path, "http://synthetic.invalid").searchParams;
        if (query.get("query_dsl")?.includes("changed")) return { items: [inventoryRow("filtered.txt")], next_cursor: null };
        return { items: [inventoryRow(query.has("cursor") ? "page-two.txt" : "page-one.txt")], next_cursor: "second-cursor" };
      }
      return contextResponse(path);
    });
    renderInventory();
    await screen.findByText("page-one.txt");
    fireEvent.click(screen.getByRole("button", { name: "Go to next page" }));
    await screen.findByText("page-two.txt");
    fireEvent.change(screen.getByPlaceholderText("Search file, path, library, share, site, or host"), { target: { value: "changed" } });
    await screen.findByText("filtered.txt");
    const changed = apiFetchMock.mock.calls.map(([path]) => String(path)).filter((path) => path.includes("/inventory/items?") && new URL(path, "http://synthetic.invalid").searchParams.get("query_dsl")?.includes("changed"));
    expect(changed).toHaveLength(1);
    expect(new URL(changed[0], "http://synthetic.invalid").searchParams.has("cursor")).toBe(false);
    expect(screen.getByRole("button", { name: "Go to previous page" })).toBeDisabled();
  });

  it("withdraws rows immediately when the same-user security profile changes", async () => {
    const fresh = pendingValue<unknown>();
    let listings = 0;
    apiFetchMock.mockImplementation((path: string) => {
      if (path.includes("/inventory/items?")) return ++listings === 1 ? Promise.resolve({ items: [inventoryRow("old-profile.txt")], next_cursor: null }) : fresh.promise;
      return Promise.resolve(contextResponse(path));
    });
    renderInventory();
    await screen.findByText("old-profile.txt");
    act(() => markSessionAuthenticated({ ...signedInUser, is_sysadmin: true }));
    expect(screen.queryByText("old-profile.txt")).not.toBeInTheDocument();
    await waitFor(() => expect(listings).toBe(2));
    await act(async () => fresh.resolve({ items: [inventoryRow("fresh-profile.txt")], next_cursor: null }));
    expect(await screen.findByText("fresh-profile.txt")).toBeInTheDocument();
  });

  it("stops reads and clears protected context when the current account loses approval", async () => {
    apiFetchMock.mockImplementation(async (path: string) => path.includes("/inventory/items?") ? { items: [inventoryRow("approved-only.txt")], next_cursor: null } : contextResponse(path));
    renderInventory();
    await screen.findByText("approved-only.txt");
    const calls = apiFetchMock.mock.calls.length;
    act(() => markSessionAuthenticated({ ...signedInUser, is_approved: false }));
    expect(screen.queryByText("approved-only.txt")).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Import scan" })).not.toBeInTheDocument();
    await act(async () => {});
    expect(apiFetchMock).toHaveBeenCalledTimes(calls);
  });

  it("withdraws table/facets after current403 and permits only an explicit fresh retry", async () => {
    let listings = 0, resources = 0;
    apiFetchMock.mockImplementation(async (path: string) => {
      if (path.includes("/inventory/items?")) {
        if (++listings > 1) throw Object.assign(new Error("Current scope denied"), { status: 403 });
        return { items: [inventoryRow("authorized.txt")], next_cursor: "old-cursor" };
      }
      if (path.includes("/inventory/resources?")) { resources++; return { items: [resourceRow("fresh-resource")], next_cursor: null }; }
      return contextResponse(path);
    });
    renderInventory();
    await screen.findByText("authorized.txt");
    fireEvent.click(screen.getByRole("button", { name: "Refresh inventory" }));
    await screen.findByText("Current scope denied");
    expect(screen.queryByText("authorized.txt")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Export CSV" })).toBeDisabled();
    expect(screen.queryByText("Common", { exact: true })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Resources" }));
    await act(async () => {});
    expect(resources).toBe(0);
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByText("fresh-resource");
    expect(resources).toBe(1);
    const path = apiFetchMock.mock.calls.map(([path]) => String(path)).find((path) => path.includes("/inventory/resources?"));
    expect(new URL(path!, "http://synthetic.invalid").searchParams.has("cursor")).toBe(false);
  });

  it("does not start a native CSV download from admission confirmed after a session boundary", async () => {
    const admission = pendingValue<unknown>();
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    apiFetchMock.mockImplementation((path: string) => {
      if (path === "/auth/me") return admission.promise;
      if (path.includes("/inventory/items?")) return Promise.resolve({ items: [inventoryRow("export-scope.txt")], next_cursor: null });
      return Promise.resolve(contextResponse(path));
    });
    try {
      renderInventory();
      await screen.findByText("export-scope.txt");
      fireEvent.click(screen.getByRole("button", { name: "Export CSV" }));
      await waitFor(() => expect(apiFetchMock).toHaveBeenCalledWith("/auth/me"));
      act(() => markSessionAuthenticated({ ...signedInUser, is_sysadmin: true }));
      await act(async () => admission.resolve({ id: signedInUser.id }));
      expect(click).not.toHaveBeenCalled();
    } finally { click.mockRestore(); }
  });
});


describe("ProjectInventoryPage private context refusals", () => {
  beforeEach(() => {
    apiFetchMock.mockReset();
    window.history.replaceState({}, "", "/projects/project-1/inventory");
    Object.defineProperty(HTMLElement.prototype, "scrollTo", { configurable: true, value: vi.fn() });
  });

  it.each([
    ["/projects/project-1", 401], ["/projects/project-1", 403], ["/projects/project-1", 404],
    ["/projects/project-1/runs?limit=200", 401], ["/projects/project-1/runs?limit=200", 403],
    ["/projects/project-1/inventory/stats", 401], ["/projects/project-1/inventory/stats", 403],
    ["/projects/project-1/inventory/investigations", 401], ["/projects/project-1/inventory/investigations", 403],
  ])("withdraws sibling rows and actions after current%s returns%d, until explicit retry", async (target, status) => {
    const deniedRead = pendingValue<unknown>();
    let targetCalls = 0;
    apiFetchMock.mockImplementation((path: string) => {
      if (path === target && ++targetCalls === 1) return deniedRead.promise;
      if (path.includes("/inventory/items?")) return Promise.resolve({ items: [inventoryRow("private-sibling.txt")], next_cursor: null });
      return Promise.resolve(contextResponse(path));
    });
    renderInventory();
    await screen.findByText("private-sibling.txt");
    await act(async () => deniedRead.reject(Object.assign(new Error("Current project read denied"), { status })));
    await waitFor(() => expect(screen.queryByText("private-sibling.txt")).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Export CSV" })).toBeDisabled();
    expect(screen.queryByRole("link", { name: "Import scan" })).not.toBeInTheDocument();
    expect(screen.queryByText("Common", { exact: true })).not.toBeInTheDocument();
    const refusedCount = apiFetchMock.mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "Resources" }));
    await act(async () => {});
    expect(apiFetchMock).toHaveBeenCalledTimes(refusedCount);
    fireEvent.click(screen.getByRole("button", { name: "Files & Folders" }));
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    await screen.findByText("private-sibling.txt");
    expect(targetCalls).toBe(2);
    expect(screen.getByRole("button", { name: "Export CSV" })).toBeEnabled();
  });

  it.each([403, 404])("ignores an obsolete context%d after a fresh same-user profile read", async (status) => {
    const previous = pendingValue<unknown>();
    let metadataReads = 0;
    apiFetchMock.mockImplementation((path: string) => {
      if (path === "/projects/project-1" && ++metadataReads === 1) return previous.promise;
      if (path.includes("/inventory/items?")) return Promise.resolve({ items: [inventoryRow("fresh-profile.txt")], next_cursor: null });
      return Promise.resolve(contextResponse(path));
    });
    renderInventory();
    await screen.findByText("fresh-profile.txt");
    act(() => markSessionAuthenticated({ ...signedInUser, is_sysadmin: true }));
    await waitFor(() => expect(metadataReads).toBe(2));
    await screen.findByText("fresh-profile.txt");
    await act(async () => previous.reject(Object.assign(new Error("Obsolete metadata denied"), { status })));
    expect(screen.getByText("fresh-profile.txt")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Export CSV" })).toBeEnabled();
  });

  it("does not start an already admitted CSV when a parallel private read denies access", async () => {
    const metadata = pendingValue<unknown>(), exportAdmission = pendingValue<unknown>();
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    apiFetchMock.mockImplementation((path: string) => {
      if (path === "/auth/me") return exportAdmission.promise;
      if (path === "/projects/project-1") return metadata.promise;
      if (path.includes("/inventory/items?")) return Promise.resolve({ items: [inventoryRow("withdraw-export.txt")], next_cursor: null });
      return Promise.resolve(contextResponse(path));
    });
    try {
      renderInventory();
      await screen.findByText("withdraw-export.txt");
      fireEvent.click(screen.getByRole("button", { name: "Export CSV" }));
      await waitFor(() => expect(apiFetchMock).toHaveBeenCalledWith("/auth/me"));
      await act(async () => {
        metadata.reject(Object.assign(new Error("Current metadata denied"), { status: 403 }));
        await Promise.resolve();
        exportAdmission.resolve({ id: signedInUser.id });
      });
      expect(click).not.toHaveBeenCalled();
      expect(screen.getByRole("button", { name: "Export CSV" })).toBeDisabled();
    } finally { click.mockRestore(); }
  });
});


it("retains project inventory when only an individual shared view is already missing", async () => {
  apiFetchMock.mockReset();
  window.history.replaceState({}, "", "/projects/project-1/inventory");
  Object.defineProperty(HTMLElement.prototype, "scrollTo", { configurable: true, value: vi.fn() });
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(true);
  apiFetchMock.mockImplementation((path: string, options?: { method?: string }) => {
    if (options?.method === "DELETE") return Promise.reject(Object.assign(new Error("Investigation not found"), { status: 404 }));
    if (path.endsWith("/inventory/investigations")) return Promise.resolve({ items: [{ id: "missing-view", name: "Already removed", description: null, target_tab: "items", definition: {}, updated_at: "2026-12-20T00:00:00Z" }], truncated: false, max_items: 200 });
    if (path.includes("/inventory/items?")) return Promise.resolve({ items: [inventoryRow("still-current.txt")], next_cursor: null });
    return Promise.resolve(contextResponse(path));
  });
  try {
    renderInventory();
    await screen.findByText("still-current.txt");
    fireEvent.click(screen.getByRole("button", { name: /Saved views/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Delete" }));
    await screen.findByRole("heading", { name: "Shared views unavailable" });
    fireEvent.click(screen.getByRole("button", { name: "Close dialog" }));
    expect(screen.getByText("still-current.txt")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Export CSV" })).toBeEnabled();
  } finally { confirm.mockRestore(); }
});
