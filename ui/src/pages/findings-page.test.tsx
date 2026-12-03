import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { FindingsPage } from "@/pages/findings-page";
import type { Finding } from "@/lib/monitoring";

const { fetchMock } = vi.hoisted(() => ({ fetchMock: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiFetch: fetchMock }));
vi.mock("@/components/evidence-report-download", () => ({ EvidenceReportDownload: () => null }));

const base = "/projects/project-1";
const finding = (id: string, title: string): Finding => ({
  id, title, project_id: "project-1", policy_id: "test-policy", policy_version: 1,
  severity: "high", status: "open", provider: "smb", occurrence_count: 1, revision: 1,
  evidence: { state: "bounded", limitations: [] },
  created_at: "2026-09-01T12:00:00Z", updated_at: "2026-09-01T12:00:00Z",
  first_seen_at: "2026-09-01T12:00:00Z", last_seen_at: "2026-09-01T12:00:00Z",
});
const alpha = finding("finding-a", "Alpha finding");
const beta = finding("finding-b", "Beta finding");
const queue = { items: [alpha, beta], summary: { open: 2, acknowledged: 0, accepted_risk: 0, resolved: 0, total: 2 }, next_cursor: "another-page" };

function renderPage(search = "") {
  return render(<MemoryRouter initialEntries={[`${base}/findings${search}`]}><Routes><Route path="/projects/:projectId/findings" element={<FindingsPage />} /></Routes></MemoryRouter>);
}

function mockApi(mutation: () => Promise<unknown> = async () => ({ ...alpha, revision: 2 })) {
  fetchMock.mockImplementation(async (path: string, init?: RequestInit) => {
    if (init?.method === "PATCH") return mutation();
    if (path === `${base}/my-role`) return { role: "operator" };
    if (path === `${base}/finding-policies`) return { items: [] };
    if (path.startsWith(`${base}/findings?`)) return queue;
    if (path === `${base}/findings/${alpha.id}`) return alpha;
    if (path === `${base}/findings/${beta.id}`) return beta;
    if (path.includes("/activity?") || path.includes("/occurrences?") || path.includes("/assignee-candidates?")) return { items: [], next_cursor: null };
    throw new Error(`Unexpected request ${path}`);
  });
}

describe("Finding action scope and recovery", () => {
  beforeEach(() => { fetchMock.mockReset(); });

  it("recovers a failed permission read through the visible retry while keeping writes unavailable", async () => {
    mockApi();
    const original = fetchMock.getMockImplementation()!;
    let attempts = 0;
    let confirm!: (value: { role: string }) => void;
    fetchMock.mockImplementation((path: string, init?: RequestInit) => {
      if (path === `${base}/my-role`) {
        attempts += 1;
        return attempts === 1 ? Promise.reject(new Error("Permission service unavailable")) : new Promise((resolve) => { confirm = resolve; });
      }
      return original(path, init);
    });
    renderPage(`?finding=${alpha.id}`);
    const pane = within(screen.getByRole("complementary", { name: "Selected finding details" }));
    const retry = await screen.findByRole("button", { name: "Retry action permissions" });
    expect(await pane.findByRole("heading", { name: alpha.title })).toBeInTheDocument();
    expect(pane.queryByLabelText("Analyst note")).not.toBeInTheDocument();
    fireEvent.click(retry);
    await waitFor(() => expect(confirm).toBeTypeOf("function"));
    expect(pane.queryByLabelText("Analyst note")).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST" || init?.method === "PATCH")).toBe(false);
    await act(async () => confirm({ role: "operator" }));
    expect(await pane.findByLabelText("Analyst note")).toBeEnabled();
    expect(attempts).toBe(2);
    expect(screen.queryByRole("button", { name: "Retry action permissions" })).not.toBeInTheDocument();
  });

  it("keeps the newly selected finding when an earlier update finishes", async () => {
    let finish!: (value: Finding) => void;
    mockApi(() => new Promise((resolve) => { finish = resolve; }));
    renderPage(`?finding=${alpha.id}`);
    const pane = within(screen.getByRole("complementary", { name: "Selected finding details" }));
    expect(await pane.findByRole("heading", { name: alpha.title })).toBeInTheDocument();
    fireEvent.change(pane.getByLabelText("Status"), { target: { value: "acknowledged" } });
    fireEvent.submit(pane.getByRole("button", { name: "Save finding update" }).closest("form")!);
    await waitFor(() => expect(finish).toBeTypeOf("function"));
    fireEvent.click(screen.getByRole("button", { name: /Beta finding/ }));
    expect(await pane.findByRole("heading", { name: beta.title })).toBeInTheDocument();
    await act(async () => finish({ ...alpha, status: "acknowledged", revision: 2 }));
    expect(pane.getByRole("heading", { name: beta.title })).toBeInTheDocument();
    expect(pane.queryByRole("heading", { name: alpha.title })).not.toBeInTheDocument();
    expect(pane.getByText("Revision 1")).toBeInTheDocument();
  });

  it("invalidates selected rows when the filter changes, including a failed refresh", async () => {
    mockApi();
    renderPage();
    fireEvent.click(await screen.findByRole("checkbox", { name: `Select ${alpha.title}` }));
    expect(screen.getByRole("region", { name: "Bulk finding actions" })).toBeInTheDocument();
    const original = fetchMock.getMockImplementation()!;
    let fail!: (reason: Error) => void;
    fetchMock.mockImplementation((path: string, init?: RequestInit) => path.startsWith(`${base}/findings?`) ? new Promise((_resolve, reject) => { fail = reject; }) : original(path, init));
    fireEvent.change(screen.getByRole("combobox", { name: "Severity" }), { target: { value: "critical" } });
    expect(screen.queryByRole("region", { name: "Bulk finding actions" })).not.toBeInTheDocument();
    await act(async () => fail(new Error("Queue unavailable")));
    expect(await screen.findByText("Findings unavailable")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Apply to selected" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
  });

  it("reports an ambiguous update without claiming it was rolled back or already reloaded", async () => {
    mockApi(async () => { throw new Error("Connection lost after request"); });
    renderPage(`?finding=${alpha.id}`);
    const pane = within(screen.getByRole("complementary", { name: "Selected finding details" }));
    expect(await pane.findByRole("heading", { name: alpha.title })).toBeInTheDocument();
    fireEvent.change(pane.getByLabelText("Analyst note"), { target: { value: "Checked the evidence" } });
    fireEvent.click(pane.getByRole("button", { name: "Save finding update" }));
    expect(await screen.findByText(/The server may have applied the update/)).toBeInTheDocument();
    expect(screen.queryByText(/The update was not applied|has been reloaded/)).not.toBeInTheDocument();
  });

  it("treats a malformed queue as unavailable instead of reporting no findings", async () => {
    mockApi();
    const original = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation((path: string, init?: RequestInit) => path.startsWith(`${base}/findings?`) ? Promise.resolve({ wrong: [] }) : original(path, init));
    renderPage();
    expect(await screen.findByText("Findings unavailable")).toBeInTheDocument();
    expect(screen.queryByText("No findings in view")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  });
});
