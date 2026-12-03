import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ComparisonPage } from "@/pages/comparison-page";

const { fetchMock } = vi.hoisted(() => ({ fetchMock: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiFetch: fetchMock, apiFetchBlob: vi.fn() }));
const root = "/projects/project-1/comparisons/comparison-1";
const comparison = {
  id: "comparison-1", source_id: "source-1", algorithm_current: true, algorithm_version: "v3", state: "complete",
  baseline_run: { id: "before", name: "Baseline", created_at: "2026-01-01T00:00:00Z" }, current_run: { id: "after", name: "Current", created_at: "2026-02-01T00:00:00Z" },
  summary: { appeared: 0, disappeared: 0, changed: 1, indeterminate: 0, total: 1, item_churn_computed: true },
  compatibility: { structural_interpretable: false, content_interpretable: false, reasons: ["Collection coverage incomplete"] },
};
const resource = { id: 17, resource_key: "resource-17", change_type: "indeterminate", provider: "smb", structural_state: "indeterminate", access_state: "indeterminate", content_state: "bounded", before: null, after: { resource_id: 20, name: "Finance", endpoint_key: "host:445", item_count: 2 }, change_categories: ["structure_not_comparable"], item_changes: { state: "computed", exact: false, total: 1, counts: { added: 1 } } };
function NavigationProbe() {
  const location = useLocation();
  const navigate = useNavigate();
  return <><output aria-label="Current query">{location.search}</output><button onClick={() => navigate(-1)}>Browser back</button></>;
}

describe("Connected comparison investigation", () => {
  beforeEach(() => {
    fetchMock.mockReset();
    window.history.replaceState(null, "", "/");
    fetchMock.mockImplementation(async (path: string) => {
      if (path === root) return comparison;
      if (path === `${root}/coverage`) return { comparison_id: "comparison-1", source_id: "source-1", conclusions_available: false, baseline: null, current: null, observed_count_deltas: { endpoints: null, resources: null, items: null }, limitations: ["Coverage unavailable"] };
      if (path.startsWith(`${root}/resource-changes?`)) return { items: [resource], next_cursor: null };
      if (path.startsWith(`${root}/item-changes?`)) return { items: [], comparison_state: "complete", algorithm_current: true, interpretation: { exact: false, limitations: ["Coverage incomplete"] } };
      throw new Error(`Unexpected path ${path}`);
    });
  });

  it.each([
    { state: "failed", action: "Retry comparison" },
    { state: "complete", action: "Retry finding evaluation" },
  ])("recovers $action permission without a browser reload or an unverified write", async ({ state, action }) => {
    const original = fetchMock.getMockImplementation()!;
    let attempts = 0;
    let confirm!: (value: { role: string }) => void;
    fetchMock.mockImplementation((path: string, init?: RequestInit) => {
      if (path === root) return Promise.resolve({ ...comparison, state, summary: { ...comparison.summary, findings_evaluation: { state: "degraded" } } });
      if (path === "/projects/project-1/my-role") {
        attempts += 1;
        return attempts === 1 ? Promise.reject(new Error("Permission service unavailable")) : new Promise((resolve) => { confirm = resolve; });
      }
      return original(path, init);
    });
    render(<MemoryRouter initialEntries={[root]}><Routes><Route path="/projects/:projectId/comparisons/:comparisonId" element={<ComparisonPage />} /></Routes></MemoryRouter>);
    const retry = await screen.findByRole("button", { name: "Retry action permissions" });
    expect(screen.queryByRole("button", { name: action })).not.toBeInTheDocument();
    fireEvent.click(retry);
    await waitFor(() => expect(confirm).toBeTypeOf("function"));
    expect(screen.queryByRole("button", { name: action })).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
    await act(async () => confirm({ role: "operator" }));
    expect(await screen.findByRole("button", { name: action })).toBeEnabled();
    expect(attempts).toBe(2);
    expect(screen.queryByRole("button", { name: "Retry action permissions" })).not.toBeInTheDocument();
  });

  it("connects source scope, resource field evidence, item scope and reports without claiming absence", async () => {
    render(<MemoryRouter initialEntries={[root]}><Routes><Route path="/projects/:projectId/comparisons/:comparisonId" element={<ComparisonPage />} /></Routes></MemoryRouter>);
    const inspect = await screen.findByRole("button", { name: "Inspect change for Finance" });
    expect(screen.getByRole("link", { name: "Changes" })).toHaveAttribute("href", "/projects/project-1/changes?source=source-1");
    expect(screen.getAllByRole("link", { name: "Source collection history" })[0]).toHaveAttribute("href", "/projects/project-1/sources/source-1/history");
    expect(await screen.findByText("Conclusions are unavailable")).toBeInTheDocument();
    fireEvent.click(inspect);
    expect(screen.getByRole("region", { name: "Resource recorded field differences" })).toBeInTheDocument();
    expect(screen.getByText(/No resource snapshot was recorded on this side/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Inspect this resource’s item changes" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Item history" })).toHaveAttribute("aria-current", "page"));
    expect(await screen.findByText("Items scoped to one resource change")).toBeInTheDocument();
    await waitFor(() => expect(fetchMock.mock.calls.some(([path]) => path.includes("item-changes?") && path.includes("resource_change_id=17"))).toBe(true));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    fireEvent.click(screen.getByText("Evidence report (HTML or JSON)", { selector: "summary" }));
    expect(screen.getByRole("button", { name: "Download HTML (printable)" })).toBeInTheDocument();
  });

  it("does not offer a report download while materialization is unfinished", async () => {
    fetchMock.mockImplementation(async (path: string) => path.endsWith("/coverage") ? { comparison_id: "comparison-1", conclusions_available: false, baseline: null, current: null, limitations: [] } : { ...comparison, state: "running" });
    render(<MemoryRouter initialEntries={[root]}><Routes><Route path="/projects/:projectId/comparisons/:comparisonId" element={<ComparisonPage />} /></Routes></MemoryRouter>);
    expect(await screen.findByText(/Comparison evidence reports become available after materialization completes/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Download JSON" })).not.toBeInTheDocument();
  });

  it("opens a scoped shared item link and clears its pagination with the resource scope", async () => {
    render(<MemoryRouter initialEntries={[`${root}?level=items&resourceChange=17&itemCursor=old-page&itemType=removed`]}><NavigationProbe /><Routes><Route path="/projects/:projectId/comparisons/:comparisonId" element={<ComparisonPage />} /></Routes></MemoryRouter>);
    expect(await screen.findByText("Items scoped to one resource change")).toBeInTheDocument();
    await waitFor(() => expect(fetchMock.mock.calls.some(([path]) => path.includes("resource_change_id=17") && path.includes("cursor=old-page") && path.includes("change_type=removed"))).toBe(true));
    fireEvent.click(screen.getByRole("button", { name: "Show all resource changes" }));
    await waitFor(() => expect(screen.queryByText("Items scoped to one resource change")).not.toBeInTheDocument());
    expect(screen.getByRole("status", { name: "Current query" })).not.toHaveTextContent("resourceChange");
    expect(screen.getByRole("status", { name: "Current query" })).not.toHaveTextContent("itemCursor");
    await waitFor(() => expect(fetchMock.mock.calls.some(([path]) => path.includes("item-changes?") && path.includes("change_type=removed") && !path.includes("cursor=") && !path.includes("resource_change_id"))).toBe(true));
  });

  it("restores the result level and resource filters from browser history", async () => {
    render(<MemoryRouter initialEntries={[`${root}?provider=smb&category=access`, `${root}?level=items&resourceChange=17`]} initialIndex={1}><NavigationProbe /><Routes><Route path="/projects/:projectId/comparisons/:comparisonId" element={<ComparisonPage />} /></Routes></MemoryRouter>);
    await screen.findByText("Items scoped to one resource change");
    fireEvent.click(screen.getByRole("button", { name: "Browser back" }));
    expect(await screen.findByRole("combobox", { name: "Provider" })).toHaveValue("smb");
    expect(screen.getByRole("combobox", { name: "Evidence category" })).toHaveValue("access");
    await waitFor(() => expect(fetchMock.mock.calls.some(([path]) => path.includes("resource-changes?") && path.includes("provider=smb") && path.includes("category=access"))).toBe(true));
  });
});
