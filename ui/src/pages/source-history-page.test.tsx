import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { SourceHistoryPage } from "@/pages/source-history-page";

const { fetchMock } = vi.hoisted(() => ({ fetchMock: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiFetch: fetchMock }));
const base = "/projects/project-1";
const path = `${base}/sources/source-1/history`;
const run = (id: string, name: string, status = "COMPLETE") => ({
  id, name, status, created_at: "2026-09-19T12:00:00Z", source_id: "source-1",
  counts: { endpoints: 4, resources: 8, items: null, errors: 11, actionable_issues: 1, connection_observations: 10 }, counts_provisional: status !== "COMPLETE",
  coverage: { state: "partial", structural_complete: true, content_complete: false, files_included: false, permissions_assessed: true, permissions_complete: false, reasons: ["Direct permissions incomplete"] },
  context: { provider: "smb" }, limitations: [],
});
const before = run("run-before", "Baseline scan");
const after = run("run-after", "Current scan");
const failed = run("run-failed", "Failed scan", "FAILED");
function mockApi(role = "operator", items = [before, after, failed]) {
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    if (url === `${base}/my-role`) return { role };
    if (url === `${base}/sources/source-1`) return { id: "source-1", display_name: "Finance network" };
    if (url.startsWith(`${path}?`)) return { source_id: "source-1", generated_at: "2026-09-19T13:00:00Z", limitations: [], items: items.map((value) => ({ run: value, comparison: null })), next_cursor: null };
    if (url.startsWith(`${base}/sources/source-1/runs/`)) {
      const selected = items.find((value) => url.endsWith(value.id));
      if (!selected) throw new Error("Selected run removed");
      return selected;
    }
    if (url === `${base}/comparisons` && init?.method === "POST") return { id: "comparison-new" };
    throw new Error(`Unexpected path: ${url}`);
  });
}
function LeaveHistory() { const navigate = useNavigate(); return <button type="button" onClick={() => navigate("/elsewhere")}>Leave history</button>; }
function show(search = "") {
  return render(<MemoryRouter initialEntries={[`${path}${search}`]}><LeaveHistory /><Routes><Route path="/projects/:projectId/sources/:sourceId/history" element={<SourceHistoryPage />} /><Route path="/projects/:projectId/comparisons/:comparisonId" element={<p>Opened durable comparison</p>} /><Route path="/elsewhere" element={<p>Another workspace</p>} /></Routes></MemoryRouter>);
}

describe("Retained source history", () => {
  beforeEach(() => { fetchMock.mockReset(); });

  it("compares distinct complete runs with explicit partial coverage and unknown counts", async () => {
    mockApi(); show();
    expect(await screen.findByRole("heading", { name: "Finance network collection history" })).toBeInTheDocument();
    expect((await screen.findAllByText("Content: Not collected")).length).toBe(3);
    expect(screen.getAllByText("Items Not recorded")).toHaveLength(3);
    expect(screen.getByRole("radio", { name: "Baseline Failed scan" })).toBeDisabled();
    fireEvent.click(screen.getByRole("radio", { name: "Baseline Baseline scan" }));
    fireEvent.click(screen.getByRole("radio", { name: "Current Current scan" }));
    const create = screen.getByRole("button", { name: "Create or open comparison" });
    await waitFor(() => expect(create).toBeEnabled());
    fireEvent.click(create);
    expect(await screen.findByText("Opened durable comparison")).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith(`${base}/comparisons`, expect.objectContaining({ method: "POST", body: JSON.stringify({ baseline_run_id: "run-before", current_run_id: "run-after" }) }));
  });

  it("preserves evidence reading for viewers and blocks comparison creation", async () => {
    mockApi("viewer"); show("?baseline=run-before&current=run-after");
    await screen.findByText(/Operators and project administrators can create comparisons/);
    expect(screen.getByRole("button", { name: "Create or open comparison" })).toBeDisabled();
    expect(screen.getByRole("link", { name: "Source comparison history" })).toHaveAttribute("href", `${base}/changes?source=source-1`);
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
  });

  it("explains retained-history emptiness without claiming no collection", async () => {
    mockApi("viewer", []); show();
    expect(await screen.findByText("No retained runs in view")).toBeInTheDocument();
    expect(screen.getByText(/Deleted runs and attempts that were never associated/)).toBeInTheDocument();
    expect(screen.queryByText("0 items")).not.toBeInTheDocument();
  });

  it("does not enable a comparison for identical or deleted selected runs", async () => {
    mockApi(); const view = show("?baseline=run-before&current=run-before");
    expect(await screen.findByText("Choose two different runs")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create or open comparison" })).toBeDisabled();
    view.unmount(); show("?baseline=run-before&current=deleted-run");
    expect(await screen.findByText("Selected runs unavailable")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create or open comparison" })).toBeDisabled();
  });

  it("clears current history and blocks actions when refreshed history and permission reads fail", async () => {
    mockApi(); show();
    await screen.findByRole("link", { name: "Current scan" });
    fetchMock.mockRejectedValue(new Error("Service unavailable"));
    fireEvent.click(screen.getByRole("button", { name: "Refresh history" }));
    expect(await screen.findByText("Collection history unavailable")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Current scan" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create or open comparison" })).toBeDisabled();
    expect(screen.queryByRole("heading", { name: "Finance network collection history" })).not.toBeInTheDocument();
  });

  it("does not navigate back into a comparison when its creation finishes after leaving history", async () => {
    mockApi(); show("?baseline=run-before&current=run-after");
    const create = screen.getByRole("button", { name: "Create or open comparison" });
    await waitFor(() => expect(create).toBeEnabled());
    let resolve!: (value: unknown) => void;
    fetchMock.mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
    fireEvent.click(create);
    fireEvent.click(screen.getByRole("button", { name: "Leave history" }));
    await act(async () => resolve({ id: "late-comparison" }));
    expect(screen.getByText("Another workspace")).toBeInTheDocument();
    expect(screen.queryByText("Opened durable comparison")).not.toBeInTheDocument();
  });
});
