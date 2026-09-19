import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ChangesPage } from "@/pages/changes-page";

const { apiFetchMock } = vi.hoisted(() => ({ apiFetchMock: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiFetch: apiFetchMock }));
const sourceId = "00000000-0000-4000-8000-000000000001";
const base = "/projects/project-1";
const comparison = {
  id: "comparison-1", state: "complete", baseline_run_id: "run-before", current_run_id: "run-after",
  baseline_run: { name: "Before", created_at: "2026-09-18T12:00:00Z" },
  current_run: { name: "After", created_at: "2026-09-19T12:00:00Z" },
  created_at: "2026-09-19T12:01:00Z", algorithm_current: true,
  compatibility: { structural_interpretable: true, access_interpretable: true, content_interpretable: true, reasons: [] },
};

function Navigation() {
  const location = useLocation();
  const navigate = useNavigate();
  return <><output aria-label="Current route">{location.search}</output><button onClick={() => navigate(-1)} type="button">Browser back</button></>;
}
function renderPage(search = "") {
  return render(<MemoryRouter initialEntries={[`${base}/changes${search}`]}><Navigation /><Routes><Route path="/projects/:projectId/changes" element={<ChangesPage />} /></Routes></MemoryRouter>);
}
function requests() {
  return apiFetchMock.mock.calls.map(([path]) => new URL(path, "http://localhost")).filter((url) => url.pathname.endsWith("/comparisons"));
}
function mockApi(response: unknown = { items: [comparison], next_cursor: null }) {
  apiFetchMock.mockImplementation(async (path: string) => {
    const url = new URL(path, "http://localhost");
    if (url.pathname.endsWith("/comparisons")) return response;
    if (url.pathname.endsWith(`/sources/${sourceId}`)) return { id: sourceId, display_name: "Finance shares" };
    if (url.pathname.endsWith("/sources")) return { items: [{ id: sourceId, display_name: "Finance shares" }], next_cursor: null };
    throw new Error(`Unexpected request ${path}`);
  });
}

describe("Changes history", () => {
  beforeEach(() => { apiFetchMock.mockReset(); });

  it("uses source and state from a saved link and follows browser navigation", async () => {
    mockApi();
    renderPage(`?source=${sourceId}&state=complete`);
    expect(await screen.findByRole("link", { name: "Inspect changes" })).toBeInTheDocument();
    expect(requests()[0].searchParams.get("source_id")).toBe(sourceId);
    expect(requests()[0].searchParams.get("state")).toBe("complete");
    expect(screen.getByRole("link", { name: "Review retained coverage history and choose comparison runs" })).toHaveAttribute("href", `${base}/sources/${sourceId}/history`);
    fireEvent.change(screen.getByRole("combobox", { name: "State" }), { target: { value: "failed" } });
    await waitFor(() => expect(requests().at(-1)?.searchParams.get("state")).toBe("failed"));
    fireEvent.click(screen.getByRole("button", { name: "Browser back" }));
    await waitFor(() => expect(requests().at(-1)?.searchParams.get("state")).toBe("complete"));
    expect(screen.getByRole("combobox", { name: "State" })).toHaveValue("complete");
  });

  it("rejects an invalid saved source filter until the operator clears it", async () => {
    mockApi();
    renderPage("?source=bad-id");
    expect(await screen.findByText("Source filter is invalid")).toBeInTheDocument();
    expect(requests()).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
    expect(await screen.findByRole("link", { name: "Inspect changes" })).toBeInTheDocument();
    expect(requests()).toHaveLength(1);
    expect(requests()[0].searchParams.has("source_id")).toBe(false);
  });

  it("does not call a legacy comparison interpretable even when its stored flags are positive", async () => {
    mockApi({ items: [{ ...comparison, algorithm_current: false, algorithm_warning: "Legacy algorithm: recreate this comparison." }], next_cursor: null });
    renderPage();
    expect(await screen.findByText("Legacy algorithm: recreate this comparison.")).toBeInTheDocument();
    expect(screen.queryByText("Published comparison is interpretable within collected scope")).not.toBeInTheDocument();
  });

  it("treats a malformed result as unavailable and clears the previous filter's rows", async () => {
    mockApi();
    renderPage();
    expect(await screen.findByRole("link", { name: "Inspect changes" })).toBeInTheDocument();
    mockApi({ wrong: [] });
    fireEvent.change(screen.getByRole("combobox", { name: "State" }), { target: { value: "failed" } });
    expect(await screen.findByText("Comparison history unavailable")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Inspect changes" })).not.toBeInTheDocument();
    expect(screen.queryByText("No comparisons in view")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  });
});
