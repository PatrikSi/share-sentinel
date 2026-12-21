import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { RunSummary } from "@/lib/run-diagnostics";
import { RunDetailPage } from "@/pages/run-detail-page";

const { apiFetchMock } = vi.hoisted(() => ({ apiFetchMock: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiFetch: apiFetchMock }));
vi.mock("@/lib/auth", () => ({ useSessionGeneration: () => 0, useSession: () => ({ status: "authenticated", user: { id: "user-1", is_active: true, is_approved: true } }) }));

const runPath = "/projects/project-1/runs/run-1";
const connection = {
  id: 100,
  severity: "error",
  category: "connection_observation",
  code: "SMB_NETWORK_FAILED",
  message: "Connection error (192.0.2.7:445) timed out",
  endpoint_key: "192.0.2.7:445",
  resource_name: null,
  path: null,
  created_at: "2026-09-19T12:00:00Z",
};
const issue = { ...connection, id: 1, category: "issue", code: "AUTH_FAILED", message: "Credentials rejected" };

function mockRun(summary: RunSummary, status = "COMPLETE", lastError?: string) {
  apiFetchMock.mockImplementation(async (path: string) => {
    const url = new URL(path, "http://localhost");
    if (path === runPath) return {
      id: "run-1", name: "Wide network import", description: null, status,
      created_at: "2026-09-19T12:00:00Z", artifact_size: 1024,
      artifact_sha256: null, artifact_content_type: "application/x-ndjson", target_scope: {},
      collection_context: null, ingest_progress: { line_offset: 65_540, last_error: lastError },
      summary: { endpoints: 0, resources: 0, items: 0, ...summary },
    };
    if (path === "/projects/project-1/my-role") return { role: "viewer" };
    if (url.pathname === `${runPath}/activity`) return { items: [{
      id: 1, ts: "2026-09-19T12:00:00Z", action: "INGEST_COMPLETED", object_type: "run", object_id: "run-1",
      metadata: { line_offset: 65_540, counts: { endpoints: 0, resources: 0, items: 0, errors: summary.errors } },
    }] };
    if (url.pathname === `${runPath}/errors`) {
      const category = url.searchParams.get("category");
      if (category === "connection_observation") return { items: [connection], next_cursor: null };
      if (category === "all") return { items: [issue, connection], next_cursor: null };
      if (category === "issue" && url.searchParams.has("cursor")) return { items: [{ ...issue, id: 2, message: "Permission denied while reading a resource" }], next_cursor: null };
      if (category === "issue") return { items: summary.actionable_issues === 0 ? [] : [issue], next_cursor: "issue-page-2" };
      throw new Error("Diagnostics must request a server-side category");
    }
    throw new Error(`Unexpected request: ${path}`);
  });
}

function CurrentLocation() {
  const location = useLocation();
  return <output aria-label="Current route">{location.pathname}{location.search}</output>;
}

function renderRun(search = "") {
  return render(<MemoryRouter initialEntries={[`${runPath}${search}`]}><CurrentLocation /><Routes><Route path="/projects/:projectId/runs/:runId" element={<RunDetailPage />} /></Routes></MemoryRouter>);
}

function diagnosticRequests(): URL[] {
  return apiFetchMock.mock.calls.map(([path]) => new URL(path, "http://localhost")).filter((url) => url.pathname === `${runPath}/errors`);
}

describe("Run diagnostics", () => {
  beforeEach(() => {
    apiFetchMock.mockReset();
    localStorage.clear();
    window.history.replaceState(null, "", "/");
  });

  it("keeps a large connection-only run neutral and drills into retained details", async () => {
    mockRun({ errors: 65_536, actionable_issues: 0, connection_observations: 65_536 });
    renderRun();

    expect(await screen.findByText("Ingest completed · no inventory collected")).toBeInTheDocument();
    expect(screen.queryByText("Recorded Collection Issues")).not.toBeInTheDocument();
    expect(screen.queryByText(/completed cleanly/)).not.toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Diagnostics" })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText(/65,536 diagnostic records/)).toBeInTheDocument());
    expect(diagnosticRequests()).toHaveLength(0);

    fireEvent.click(screen.getByRole("button", { name: "View connection observations" }));
    expect(await screen.findByText("Selected Connection Observation")).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Diagnostic category" })).toHaveValue("connection_observation");
    expect(screen.getAllByText(connection.message)).toHaveLength(2);
    expect(screen.getByText(/Original recorded severity: error/)).toHaveTextContent("Older SMB timeout records may include sign-in timeouts");
    expect(screen.getByLabelText("Current route")).toHaveTextContent("view=issues&category=connection_observation");
    expect(diagnosticRequests().every((url) => url.searchParams.get("category") === "connection_observation")).toBe(true);
  });

  it("opens a direct connection-category link and preserves the server-side category when searching", async () => {
    mockRun({ errors: 65_537, actionable_issues: 1, connection_observations: 65_536 });
    renderRun("?view=issues&category=connection_observation");

    expect(await screen.findByText("Selected Connection Observation")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Diagnostics/ })).toHaveAttribute("aria-selected", "true");
    expect(screen.queryByRole("combobox", { name: "Recorded severity" })).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole("textbox", { name: "Search diagnostic text" }), { target: { value: "192.0.2.7" } });
    await waitFor(() => expect(diagnosticRequests().some((url) => url.searchParams.get("search") === "192.0.2.7")).toBe(true));
    expect(diagnosticRequests().every((url) => url.searchParams.get("category") === "connection_observation")).toBe(true);

    fireEvent.click(screen.getByRole("tab", { name: "Overview" }));
    await waitFor(() => expect(diagnosticRequests().some((url) => url.searchParams.get("category") === "issue" && !url.searchParams.has("search") && !url.searchParams.has("cursor"))).toBe(true));
    expect(screen.getByText("Recorded Collection Issues")).toBeInTheDocument();
  });

  it("prioritizes collection issues and resets pagination and severity when switching categories", async () => {
    mockRun({ errors: 65_538, actionable_issues: 2, connection_observations: 65_536 });
    renderRun("?view=issues");

    expect(await screen.findByText("Selected Collection Issue")).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Diagnostic category" })).toHaveValue("issue");
    expect(screen.queryByText(connection.message)).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole("combobox", { name: "Recorded severity" }), { target: { value: "error" } });
    const pagination = within(screen.getByRole("navigation", { name: "Run diagnostics pagination" }));
    await waitFor(() => expect(pagination.getByRole("button", { name: "Next" })).toBeEnabled());
    fireEvent.click(pagination.getByRole("button", { name: "Next" }));
    expect((await screen.findAllByText("Permission denied while reading a resource")).length).toBeGreaterThan(0);
    expect(pagination.getByText("Page 2")).toBeInTheDocument();

    fireEvent.change(screen.getByRole("combobox", { name: "Diagnostic category" }), { target: { value: "connection_observation" } });
    expect(await screen.findByText("Selected Connection Observation")).toBeInTheDocument();
    expect(pagination.getByText("Page 1")).toBeInTheDocument();
    const connectionRequests = diagnosticRequests().filter((url) => url.searchParams.get("category") === "connection_observation");
    expect(connectionRequests.length).toBeGreaterThan(0);
    expect(connectionRequests.every((url) => !url.searchParams.has("cursor") && !url.searchParams.has("severity"))).toBe(true);

    fireEvent.change(screen.getByRole("combobox", { name: "Diagnostic category" }), { target: { value: "all" } });
    expect(await screen.findByText("Selected Collection Issue")).toBeInTheDocument();
    expect(screen.getByText(connection.message)).toBeInTheDocument();
    expect(screen.getByLabelText("Current route")).toHaveTextContent("category=all");
  });

  it("keeps legacy counts and actual worker failures visible", async () => {
    mockRun({ errors: 3 }, "FAILED", "Artifact parsing failed at line 42");
    renderRun();

    expect(await screen.findByText("Ingest failed before completion")).toBeInTheDocument();
    expect(screen.getByText("Recorded Collection Issues")).toBeInTheDocument();
    expect(screen.getByText(/3 warning or error records were captured/)).toBeInTheDocument();
    expect(screen.getAllByText("Artifact parsing failed at line 42").length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: "View connection observations" })).not.toBeInTheDocument();
  });
});
