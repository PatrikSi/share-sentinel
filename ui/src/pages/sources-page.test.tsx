import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SourcesPage } from "@/pages/sources-page";
import type { MonitoringSource } from "@/lib/monitoring";

const { fetchMock } = vi.hoisted(() => ({ fetchMock: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiFetch: fetchMock }));
const base = "/projects/project-1";
const source = (id: string, display_name: string): MonitoringSource => ({
  id, display_name, project_id: "project-1", source_key: `${id}-key`, provider: "smb", enabled: true,
  coverage: { state: "complete" }, freshness: { state: "fresh" }, health_status: "healthy",
  created_at: "2026-09-01T12:00:00Z", updated_at: "2026-09-01T12:00:00Z",
});
const alpha = source("source-a", "Alpha source");
const beta = source("source-b", "Beta source");
function mockApi(mutation: () => Promise<unknown> = async () => alpha) {
  fetchMock.mockImplementation(async (path: string, init?: RequestInit) => {
    if (init?.method === "PATCH") return mutation();
    if (path === `${base}/my-role`) return { role: "admin" };
    if (path.startsWith(`${base}/sources?`)) return { items: [alpha, beta], next_cursor: "next-page" };
    if (path === `${base}/sources/${alpha.id}`) return alpha;
    if (path === `${base}/sources/${beta.id}`) return beta;
    throw new Error(`Unexpected request ${path}`);
  });
}
function renderPage(search = "") {
  return render(<MemoryRouter initialEntries={[`${base}/sources${search}`]}><Routes><Route path="/projects/:projectId/sources" element={<SourcesPage />} /></Routes></MemoryRouter>);
}

describe("Source action scope and recovery", () => {
  beforeEach(() => { fetchMock.mockReset(); });

  it("recovers a failed permission read through the visible retry while keeping configuration unavailable", async () => {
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
    renderPage(`?source=${alpha.id}`);
    const pane = within(screen.getByRole("complementary", { name: "Selected source details" }));
    const retry = await screen.findByRole("button", { name: "Retry action permissions" });
    expect(await pane.findByRole("heading", { name: alpha.display_name })).toBeInTheDocument();
    expect(pane.queryByLabelText("Display name")).not.toBeInTheDocument();
    fireEvent.click(retry);
    await waitFor(() => expect(confirm).toBeTypeOf("function"));
    expect(pane.queryByLabelText("Display name")).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST" || init?.method === "PATCH")).toBe(false);
    await act(async () => confirm({ role: "admin" }));
    expect(await pane.findByLabelText("Display name")).toBeEnabled();
    expect(attempts).toBe(2);
    expect(screen.queryByRole("button", { name: "Retry action permissions" })).not.toBeInTheDocument();
  });

  it("keeps the selected source and its draft when an earlier source update finishes", async () => {
    let finish!: (value: MonitoringSource) => void;
    mockApi(() => new Promise((resolve) => { finish = resolve; }));
    renderPage(`?source=${alpha.id}`);
    const pane = within(screen.getByRole("complementary", { name: "Selected source details" }));
    expect(await pane.findByRole("heading", { name: alpha.display_name })).toBeInTheDocument();
    fireEvent.change(pane.getByLabelText("Display name"), { target: { value: "Alpha renamed" } });
    fireEvent.submit(pane.getByRole("button", { name: "Save source settings" }).closest("form")!);
    await waitFor(() => expect(finish).toBeTypeOf("function"));
    fireEvent.click(screen.getByRole("button", { name: /Beta source/ }));
    expect(await pane.findByRole("heading", { name: beta.display_name })).toBeInTheDocument();
    await act(async () => finish({ ...alpha, display_name: "Alpha renamed" }));
    expect(pane.getByRole("heading", { name: beta.display_name })).toBeInTheDocument();
    expect(pane.getByLabelText("Display name")).toHaveValue(beta.display_name);
    expect(pane.queryByRole("heading", { name: "Alpha renamed" })).not.toBeInTheDocument();
  });

  it("treats a malformed source list as unavailable and disables pagination", async () => {
    mockApi();
    const original = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation((path: string, init?: RequestInit) => path.startsWith(`${base}/sources?`) ? Promise.resolve({ wrong: [] }) : original(path, init));
    renderPage();
    expect(await screen.findByText("Sources unavailable")).toBeInTheDocument();
    expect(screen.queryByText("No sources in view")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  });
});
