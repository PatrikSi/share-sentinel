import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useNavigate } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ComparisonItemChanges, itemInventoryLink } from "@/components/comparison-item-changes";
import { SnapshotFieldDiff, ITEM_DIFF_FIELDS } from "@/components/snapshot-field-diff";
import { parseInventoryQuery } from "@/lib/inventory-query";

const { fetchMock } = vi.hoisted(() => ({ fetchMock: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiFetch: fetchMock }));
const before = { path: '\\Folder\\"Quarterly".csv', name: '"Quarterly".csv', endpoint_key: "host:445", resource_name: 'Finance "Team"', resource_id: 10, run_id: "run-before", size_bytes: 1024, mtime: "2026-01-01T00:00:00Z", permission_evidence_hash: "first-hash", permission_comparable: false };
const after = { ...before, run_id: "run-after", resource_id: 20, size_bytes: 1025, mtime: "2026-02-01T00:00:00Z", permission_evidence_hash: "second-hash" };
const row = { id: 1, resource_change_id: 17, change_type: "metadata_changed", evidence_state: "bounded", before, after, limitations: ["Direct permission coverage was incomplete"], change_categories: ["metadata", "permission_evidence"], match: { basis: "stable_item_id", quality: "strong" } };
const resultPage = { items: [row], next_cursor: null, comparison_state: "complete", algorithm_current: true, interpretation: { state: "computed", exact: true, limitations: [] } };

function HistoryBack() { const navigate = useNavigate(); return <button onClick={() => navigate(-1)} type="button">Browser back</button>; }
function show(entries = ["/?level=items&resourceChange=17"], index?: number) {
  return render(<MemoryRouter initialEntries={entries} initialIndex={index}><HistoryBack /><ComparisonItemChanges projectId="project-1" comparisonId="comparison-1" baselineRunId="run-before" currentRunId="run-after" /></MemoryRouter>);
}

describe("Comparison evidence details", () => {
  beforeEach(() => { fetchMock.mockReset(); fetchMock.mockResolvedValue(resultPage); });

  it("shows exact retained values, visible limitations and correctly scoped inventory pivots", async () => {
    show();
    expect(await screen.findByText("Item history is exact for the published scope")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Inspect change/ }));
    const detail = within(screen.getByRole("region", { name: "Item change 1 details" }));
    expect(detail.getByText("Direct permission coverage was incomplete")).toBeInTheDocument();
    expect(detail.getByText("1,024")).toBeInTheDocument();
    expect(detail.getByText("1,025")).toBeInTheDocument();
    expect(detail.getByText(/Permission entries and effective rights cannot be reconstructed/)).toBeInTheDocument();
    for (const side of ["Baseline", "Current"] as const) {
      const href = detail.getByRole("link", { name: `${side} item in scoped inventory` }).getAttribute("href") || "";
      const params = new URL(href, "http://localhost").searchParams;
      expect(params.get("runs")).toBe(side === "Baseline" ? "run-before" : "run-after");
      expect(params.get("evidenceResource")).toBe(side === "Baseline" ? "10" : "20");
      expect(params.get("includeDeleted")).toBe("1");
      expect(parseInventoryQuery(params.get("queryDsl") || "")[0].map((clause) => clause.value)).toEqual([before.endpoint_key, before.resource_name, before.path]);
    }
    expect(fetchMock.mock.calls[0][0]).toContain("resource_change_id=17");
  });

  it("withdraws exact conclusions and stale rows immediately when a filter request fails", async () => {
    show(); await screen.findByText("Item history is exact for the published scope");
    let reject!: (reason: Error) => void;
    fetchMock.mockImplementation(() => new Promise((_, fail) => { reject = fail; }));
    fireEvent.change(screen.getByRole("searchbox", { name: "Search item history" }), { target: { value: "missing" } });
    expect(screen.queryByText("Item history is exact for the published scope")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Inspect change/ })).not.toBeInTheDocument();
    await waitFor(() => expect(fetchMock.mock.calls.some(([path]) => path.includes("q=missing"))).toBe(true));
    await act(async () => reject(new Error("History service unavailable")));
    expect(await screen.findByText("Item changes unavailable")).toBeInTheDocument();
    expect(screen.queryByText("No item changes in view")).not.toBeInTheDocument();
  });

  it("does not promote obsolete algorithm rows to current exact evidence", async () => {
    fetchMock.mockResolvedValue({ ...resultPage, algorithm_current: false, algorithm_warning: "Legacy algorithm needs recomputation" });
    show();
    expect(await screen.findByText("Item history authority is unavailable")).toBeInTheDocument();
    expect(screen.getByText("Legacy algorithm needs recomputation")).toBeInTheDocument();
    expect(screen.queryByText("Item history is exact for the published scope")).not.toBeInTheDocument();
  });

  it("restores committed search and category filters on browser history navigation", async () => {
    show(["/?level=items&itemType=removed&itemQ=older", "/?level=items&itemType=moved&itemQ=newer"], 1);
    await screen.findByText("Item history is exact for the published scope");
    expect(screen.getByRole("searchbox", { name: "Search item history" })).toHaveValue("newer");
    fireEvent.click(screen.getByRole("button", { name: "Browser back" }));
    await waitFor(() => expect(screen.getByRole("searchbox", { name: "Search item history" })).toHaveValue("older"));
    expect(screen.getByRole("combobox", { name: "Change type" })).toHaveValue("removed");
    await waitFor(() => expect(fetchMock.mock.calls.some(([path]) => path.includes("change_type=removed") && path.includes("q=older"))).toBe(true));
  });

  it("does not request an invalid resource filter or invent a broad item pivot", async () => {
    show(["/?level=items&resourceChange=invalid"]);
    expect(await screen.findByText("Invalid resource change reference")).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(itemInventoryLink("p", "run", { path: "item", resource_id: 1 })).toBeNull();
    expect(itemInventoryLink("p", "run", { ...before, path: " trailing " })).toBeNull();
  });

  it("represents a missing snapshot as unavailable evidence, with unchanged fields optional", () => {
    render(<SnapshotFieldDiff before={null} after={{ path: "new-item", size_bytes: null }} fields={ITEM_DIFF_FIELDS} />);
    expect(screen.getAllByText("No baseline snapshot")).toHaveLength(2);
    expect(screen.getByText("Not recorded")).toBeInTheDocument();
    expect(screen.queryByText("Not present")).not.toBeInTheDocument();
  });
});
