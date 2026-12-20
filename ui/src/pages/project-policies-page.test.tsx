import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate, useParams } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  markSessionAnonymous,
  markSessionAuthenticated,
  sessionGeneration,
  type SessionUser,
} from "@/lib/auth";
import { DashboardWorkspaceProvider } from "@/lib/dashboard-workspace";
import {
  PolicyPublicationProvider,
  usePolicyPublication,
  type PolicyPublicationOperation,
} from "@/lib/policy-publication";
import { ProjectPoliciesPage } from "@/pages/project-policies-page";
import {
  configurationFixture,
  historyFixture,
  policySubjectId,
  previewFixture,
} from "@/test/policy-fixtures";

const { apiFetchMock } = vi.hoisted(() => ({ apiFetchMock: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiFetch: apiFetchMock }));
const user: SessionUser = {
  id: "reader-a",
  email: "reader@example.test",
  is_active: true,
  is_sysadmin: false,
  is_approved: true,
  approved_at: null,
  approved_by_user_id: null,
  ui_theme: "system",
};
const base = "/projects/project-a/policy-configuration";
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((done, fail) => {
    resolve = done;
    reject = fail;
  });
  return { promise, resolve, reject };
}
function Navigation() {
  const navigate = useNavigate();
  return (
    <>
      <button onClick={() => navigate("/projects/project-b/policies")}>Open project B</button>
      <button onClick={() => navigate("/projects/project-a/policies")}>Return project A</button>
    </>
  );
}
let publicationActions!: ReturnType<typeof usePolicyPublication>;
function PublicationObserver() {
  publicationActions = usePolicyPublication();
  return null;
}
function PageRoute() {
  const { projectId } = useParams();
  return <ProjectPoliciesPage key={projectId} />;
}
function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/projects/project-a/policies"]}>
      <PolicyPublicationProvider>
        <PublicationObserver />
        <DashboardWorkspaceProvider>
          <Navigation />
          <Routes>
            <Route path="/projects/:projectId/policies" element={<PageRoute />} />
          </Routes>
        </DashboardWorkspaceProvider>
      </PolicyPublicationProvider>
    </MemoryRouter>,
  );
}
function mockApi(
  options: {
    role?: string;
    mutation?: (path: string, init: RequestInit) => Promise<unknown>;
    preview?: (path: string, init: RequestInit) => Promise<unknown>;
  } = {},
) {
  let configuration = configurationFixture();
  apiFetchMock.mockImplementation(async (path: string, init: RequestInit = {}) => {
    if (init.method) {
      if (path.endsWith("/preview"))
        return options.preview ? options.preview(path, init) : previewFixture();
      if (options.mutation) return options.mutation(path, init);
      configuration = configurationFixture(configuration.revision + 1);
      const body = JSON.parse(init.body as string);
      if (body.policies)
        for (const patch of body.policies)
          configuration.policies = configuration.policies.map((row) =>
            row.id === patch.id ? { ...row, ...patch } : row,
          );
      return configuration;
    }
    if (path === "/projects")
      return [
        { id: "project-a", name: "Project A" },
        { id: "project-b", name: "Project B" },
      ];
    if (path.endsWith("/my-role")) return { role: options.role || "admin" };
    if (path.includes("/policy-configuration/history?")) return historyFixture();
    if (path.endsWith("/policy-configuration")) return configuration;
    if (path.includes("/runs?"))
      return {
        items: [{ id: policySubjectId, name: "Complete retained run", status: "complete" }],
        next_cursor: "older",
      };
    if (path.includes("/comparisons?"))
      return { items: [{ id: policySubjectId, state: "complete" }], next_cursor: null };
    throw new Error(`Unexpected request ${path}`);
  });
}
async function ready() {
  await waitFor(() =>
    expect(screen.getByLabelText("Minimum observed SMB write capabilities")).toBeEnabled(),
  );
}
async function edit() {
  await ready();
  fireEvent.click(screen.getByLabelText("Enabled: Anonymous SharePoint access"));
}
function confirm() {
  fireEvent.click(screen.getByRole("button", { name: "Confirm policy publication" }));
}

describe("project policy configuration workflows", () => {
  beforeEach(() => {
    apiFetchMock.mockReset();
    markSessionAuthenticated(user);
  });
  afterEach(() => {
    markSessionAnonymous();
    vi.restoreAllMocks();
  });

  it.each(["viewer", "operator"])(
    "lets a %s read settings/history without preview or publication authority",
    async (role) => {
      mockApi({ role });
      renderPage();
      expect(await screen.findByText("Current revision 2")).toBeInTheDocument();
      expect(screen.getByLabelText("Minimum observed SMB write capabilities")).toBeDisabled();
      expect(screen.getByRole("button", { name: "Review policy publication" })).toBeDisabled();
      expect(screen.queryByRole("button", { name: "Preview policy draft" })).not.toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: "Review return to built-in defaults" }),
      ).not.toBeInTheDocument();
      expect(apiFetchMock.mock.calls.some(([, init]) => init?.method)).toBe(false);
    },
  );

  it("retries a transient permission failure without reading settings while role is unknown", async () => {
    mockApi();
    const original = apiFetchMock.getMockImplementation()!;
    let roles = 0;
    apiFetchMock.mockImplementation((path: string, init?: RequestInit) =>
      path.endsWith("/my-role") && roles++ === 0
        ? Promise.reject(new Error("Permission service unavailable"))
        : original(path, init),
    );
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Retry policy permissions" }));
    await ready();
    expect(roles).toBe(2);
    expect(apiFetchMock.mock.calls.filter(([path]) => path === base)).toHaveLength(1);
  });

  it("confirms exact partial overrides and revision, serializes publication, then refreshes immutable history", async () => {
    const pending = deferred<unknown>();
    mockApi({ mutation: () => pending.promise });
    renderPage();
    await edit();
    expect(screen.getAllByRole("spinbutton")).toHaveLength(1);
    fireEvent.change(screen.getByLabelText("Minimum observed SMB write capabilities"), {
      target: { value: "3" },
    });
    fireEvent.change(screen.getByLabelText("Publication note (optional)"), {
      target: { value: "Reviewed capability observations" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Review policy publication" }));
    const dialog = within(screen.getByRole("dialog", { name: "Review policy publication" }));
    expect(dialog.getByText(/Project A/)).toBeInTheDocument();
    expect(dialog.getByText(/Expected current revision/)).toHaveTextContent("2");
    expect(apiFetchMock.mock.calls.some(([, init]) => init?.method === "PUT")).toBe(false);
    confirm();
    confirmIfPresent();
    expect(apiFetchMock.mock.calls.filter(([, init]) => init?.method === "PUT")).toHaveLength(1);
    expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(false);
    const [path, init] = apiFetchMock.mock.calls.find(([, init]) => init?.method === "PUT")!;
    expect(path).toBe(base);
    expect(JSON.parse(init.body as string)).toEqual({
      expected_revision: 2,
      note: "Reviewed capability observations",
      policies: [
        { id: "sharepoint.anonymous_access", enabled: false },
        { id: "smb.write_observed", thresholds: { minimum_allowed_capabilities: 3 } },
      ],
    });
    await act(async () => pending.resolve(configurationFixture(3)));
    expect(await screen.findByText("Current revision 3")).toBeInTheDocument();
    await waitFor(() =>
      expect(apiFetchMock.mock.calls.filter(([path]) => path.includes("/history?"))).toHaveLength(2),
    );
    expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(true);
  });

  it("requires reviewed draft discard before rechecking permissions and current configuration", async () => {
    mockApi();
    renderPage();
    await edit();
    fireEvent.click(screen.getByRole("button", { name: "Reload current policy settings" }));
    expect(screen.getByRole("dialog", { name: "Discard draft and reload?" })).toBeInTheDocument();
    expect(apiFetchMock.mock.calls.filter(([path]) => path === base)).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByLabelText("Enabled: Anonymous SharePoint access")).not.toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "Reload current policy settings" }));
    fireEvent.click(screen.getByRole("button", { name: "Discard draft and reload" }));
    await ready();
    expect(screen.getByLabelText("Enabled: Anonymous SharePoint access")).toBeChecked();
    expect(apiFetchMock.mock.calls.filter(([path]) => path.endsWith("/my-role"))).toHaveLength(2);
  });

  it("prevents invalid numeric thresholds from reaching preview or publication", async () => {
    mockApi();
    renderPage();
    await edit();
    fireEvent.change(screen.getByLabelText("Minimum observed SMB write capabilities"), {
      target: { value: "7" },
    });
    expect(screen.getByRole("button", { name: "Review policy publication" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Preview policy draft" })).toBeDisabled();
    expect(screen.getByText(/Choose an integer SMB threshold/)).toBeInTheDocument();
    expect(apiFetchMock.mock.calls.some(([, init]) => init?.method)).toBe(false);
  });

  it.each([409, 503])(
    "reconciles an unconfirmed/stale %s publication through explicit reload without replay",
    async (status) => {
      mockApi({
        mutation: async () => {
          throw Object.assign(new Error("Publication unavailable"), { status });
        },
      });
      renderPage();
      await edit();
      fireEvent.click(screen.getByRole("button", { name: "Review policy publication" }));
      confirm();
      expect(await screen.findByText("Reload required before further publication")).toBeInTheDocument();
      expect(screen.queryByLabelText("Minimum observed SMB write capabilities")).not.toBeInTheDocument();
      const original = apiFetchMock.getMockImplementation()!;
      apiFetchMock.mockImplementation((path: string, init?: RequestInit) =>
        path === base && !init?.method ? Promise.resolve(configurationFixture(3)) : original(path, init),
      );
      fireEvent.click(screen.getByRole("button", { name: "Reload current policy settings" }));
      expect(screen.getByRole("dialog", { name: "Discard draft and reload?" })).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "Discard draft and reload" }));
      await ready();
      expect(screen.getByText("Current revision 3")).toBeInTheDocument();
      expect(apiFetchMock.mock.calls.filter(([, init]) => init?.method === "PUT")).toHaveLength(1);
    },
  );

  it("withdraws already-visible settings/history/drafts on a fresh private denial and retries the current role", async () => {
    mockApi();
    renderPage();
    await edit();
    const original = apiFetchMock.getMockImplementation()!;
    let denied = true;
    apiFetchMock.mockImplementation((path: string, init?: RequestInit) =>
      path.includes("/history?") && denied
        ? Promise.reject(Object.assign(new Error("Access denied"), { status: 403 }))
        : path.endsWith("/my-role") && !denied
          ? Promise.resolve({ role: "viewer" })
          : original(path, init),
    );
    fireEvent.click(screen.getByRole("button", { name: "Reload configuration history" }));
    expect(await screen.findByText("Policy permissions unavailable")).toBeInTheDocument();
    expect(screen.queryByText("Current revision 2")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Minimum observed SMB write capabilities")).not.toBeInTheDocument();
    expect(screen.queryByText("Earlier reviewed configuration")).not.toBeInTheDocument();
    denied = false;
    fireEvent.click(screen.getByRole("button", { name: "Retry policy permissions" }));
    expect(await screen.findByText("Read-only project policy settings")).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByLabelText("Minimum observed SMB write capabilities")).toBeDisabled(),
    );
  });

  it("does not let an old project's ignored-abort denial withdraw another project", async () => {
    mockApi();
    renderPage();
    await ready();
    const original = apiFetchMock.getMockImplementation()!,
      pending = deferred<unknown>();
    apiFetchMock.mockImplementation((path: string, init?: RequestInit) =>
      path.startsWith(base) && path.includes("/history?") ? pending.promise : original(path, init),
    );
    fireEvent.click(screen.getByRole("button", { name: "Reload configuration history" }));
    fireEvent.click(screen.getByRole("button", { name: "Open project B" }));
    await ready();
    await act(async () => pending.reject(Object.assign(new Error("Old denial"), { status: 403 })));
    expect(screen.queryByText("Policy permissions unavailable")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Minimum observed SMB write capabilities")).toBeEnabled();
  });

  it("rejects an old actor's ignored-abort configuration after a session transition on the same project", async () => {
    mockApi();
    const original = apiFetchMock.getMockImplementation()!;
    const pending = deferred<unknown>();
    let newReader = false,
      reads = 0;
    apiFetchMock.mockImplementation((path: string, init?: RequestInit) => {
      if (path === base && !init?.method) {
        reads++;
        return newReader
          ? Promise.resolve(configurationFixture(4))
          : reads > 1
            ? pending.promise
            : original(path, init);
      }
      if (path.endsWith("/my-role") && newReader) return Promise.resolve({ role: "viewer" });
      return original(path, init);
    });
    renderPage();
    await ready();
    fireEvent.click(screen.getByRole("button", { name: "Reload current policy settings" }));
    await waitFor(() => expect(reads).toBe(2));
    newReader = true;
    act(() => {
      markSessionAnonymous();
      markSessionAuthenticated({ ...user, id: "reader-b" });
    });
    expect(await screen.findByText("Current revision 4")).toBeInTheDocument();
    await act(async () => pending.resolve(configurationFixture(2)));
    expect(screen.getByText("Current revision 4")).toBeInTheDocument();
    expect(screen.queryByText("Current revision 2")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Minimum observed SMB write capabilities")).toBeDisabled();
  });

  it("previews only the explicit retained subject/draft with incomplete coverage, then drops obsolete results on edit", async () => {
    const pending = deferred<unknown>();
    mockApi({ preview: () => pending.promise });
    renderPage();
    await edit();
    fireEvent.change(screen.getByLabelText("Preview subject ID"), {
      target: { value: policySubjectId },
    });
    fireEvent.click(screen.getByRole("button", { name: "Preview policy draft" }));
    const [, init] = apiFetchMock.mock.calls.find(([path]) => path.endsWith("/preview"))!;
    expect(JSON.parse(init.body as string)).toEqual({
      subject: { kind: "run", id: policySubjectId },
      policies: [{ id: "sharepoint.anonymous_access", enabled: false }],
      limit: 200,
    });
    fireEvent.change(screen.getByLabelText("Minimum observed SMB write capabilities"), {
      target: { value: "2" },
    });
    expect(init.signal.aborted).toBe(true);
    await act(async () => pending.resolve(previewFixture()));
    expect(screen.queryByText(/Preview of run/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Preview policy draft" }));
    expect(await screen.findByText(/Preview of run/)).toBeInTheDocument();
    expect(
      screen.getByText(/row limit was not reached; collection coverage is still incomplete/),
    ).toBeInTheDocument();
    expect(screen.getByText(/Zero matches do not prove absence/)).toBeInTheDocument();
  });

  it("requires reload when a preview reveals a newer server configuration revision", async () => {
    mockApi({ preview: async () => previewFixture(3) });
    renderPage();
    await ready();
    fireEvent.change(screen.getByLabelText("Preview subject ID"), {
      target: { value: policySubjectId },
    });
    fireEvent.click(screen.getByRole("button", { name: "Preview policy draft" }));
    expect(await screen.findByText("Reload required before further publication")).toBeInTheDocument();
    expect(screen.queryByText(/Preview of run/)).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Minimum observed SMB write capabilities")).not.toBeInTheDocument();
  });

  it("keeps current settings admitted when a selected retained preview subject is missing", async () => {
    mockApi({
      preview: async () => {
        throw Object.assign(new Error("Retained subject not found"), { status: 404 });
      },
    });
    renderPage();
    await ready();
    fireEvent.change(screen.getByLabelText("Preview subject ID"), {
      target: { value: policySubjectId },
    });
    fireEvent.click(screen.getByRole("button", { name: "Preview policy draft" }));
    expect(await screen.findByText("Retained subject not found")).toBeInTheDocument();
    expect(screen.getByText("Current revision 2")).toBeInTheDocument();
    expect(screen.queryByText("Policy permissions unavailable")).not.toBeInTheDocument();
  });

  it("loads bounded complete snapshot options only on demand and validates the subject UUID locally", async () => {
    mockApi();
    renderPage();
    await ready();
    expect(apiFetchMock.mock.calls.some(([path]) => path.includes("/runs?"))).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Load recent complete snapshots" }));
    expect(await screen.findByRole("option", { name: /Complete retained run/ })).toBeInTheDocument();
    expect(
      apiFetchMock.mock.calls.some(
        ([path]) => path === "/projects/project-a/runs?status=complete&limit=50",
      ),
    ).toBe(true);
    fireEvent.change(screen.getByLabelText("Preview subject ID"), {
      target: { value: "wrong-project/arbitrary-path" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Preview policy draft" }));
    expect(screen.getByText(/Enter the UUID/)).toBeInTheDocument();
    expect(apiFetchMock.mock.calls.some(([path]) => path.endsWith("/preview"))).toBe(false);
    fireEvent.change(screen.getByLabelText("Snapshot kind"), { target: { value: "comparison" } });
    expect(screen.getByLabelText("Preview subject ID")).toHaveValue("");
  });

  it("paginates immutable history without reloading current configuration and confirms rollback as a new revision", async () => {
    mockApi();
    const original = apiFetchMock.getMockImplementation()!;
    apiFetchMock.mockImplementation((path: string, init?: RequestInit) =>
      path.includes("/history?")
        ? Promise.resolve(
            path.includes("cursor=2")
              ? { items: [historyFixture().items[1]], next_cursor: null }
              : { items: [historyFixture().items[0]], next_cursor: "2" },
          )
        : original(path, init),
    );
    renderPage();
    await ready();
    fireEvent.click(screen.getByRole("button", { name: "Older revisions" }));
    fireEvent.click(await screen.findByRole("button", { name: "Review rollback to revision 1" }));
    expect(screen.getByRole("dialog")).toHaveTextContent("Success creates revision 3");
    confirm();
    expect(await screen.findByText("Current revision 3")).toBeInTheDocument();
    const [path, init] = apiFetchMock.mock.calls.find(([path]) => path.endsWith("/rollback"))!;
    expect(path).toBe(`${base}/rollback`);
    expect(JSON.parse(init.body as string)).toEqual({
      expected_revision: 2,
      target_revision: 1,
      note: "",
    });
    expect(
      apiFetchMock.mock.calls.filter(([path, init]) => path === base && !init?.method),
    ).toHaveLength(1);
  });

  it("confirms built-in defaults as a new revision rather than deleting history", async () => {
    mockApi();
    renderPage();
    await ready();
    fireEvent.click(screen.getByRole("button", { name: "Review return to built-in defaults" }));
    expect(screen.getByRole("dialog")).toHaveTextContent("built-in catalogue version 1 defaults");
    confirm();
    await screen.findByText("Current revision 3");
    const [, init] = apiFetchMock.mock.calls.find(([path]) => path.endsWith("/rollback"))!;
    expect(JSON.parse(init.body as string).target_revision).toBe(0);
  });

  it.each(["confirmed", "uncertain"] as const)(
    "reconciles an arbitrary A→B→A %s outcome without replaying the old publication",
    async (outcome) => {
      const pending = deferred<unknown>();
      mockApi({ mutation: () => pending.promise });
      const original = apiFetchMock.getMockImplementation()!;
      let serverRevision = 2;
      apiFetchMock.mockImplementation((path: string, init?: RequestInit) =>
        path === base && !init?.method
          ? Promise.resolve(configurationFixture(serverRevision))
          : original(path, init),
      );
      renderPage();
      await edit();
      fireEvent.click(screen.getByRole("button", { name: "Review policy publication" }));
      confirm();
      fireEvent.click(screen.getByRole("button", { name: "Open project B" }));
      await screen.findByText("Current revision 2");
      expect(screen.getByLabelText("Minimum observed SMB write capabilities")).toBeDisabled();
      fireEvent.click(screen.getByRole("button", { name: "Return project A" }));
      await screen.findByText("Current revision 2");
      expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(false);
      serverRevision = 3;
      await act(async () =>
        outcome === "confirmed"
          ? pending.resolve(configurationFixture(3))
          : pending.reject(Object.assign(new Error("Acknowledgement unavailable"), { status: 503 })),
      );
      expect(
        await screen.findByRole("complementary", { name: "Policy publication outcome" }),
      ).toBeInTheDocument();
      expect(await screen.findByText("Current revision 3")).toBeInTheDocument();
      fireEvent.click(screen.getByRole("button", { name: "Dismiss publication notice" }));
      if (outcome === "uncertain") {
        expect(screen.getByText("Reload required before further publication")).toBeInTheDocument();
        expect(screen.getByLabelText("Minimum observed SMB write capabilities")).toBeDisabled();
        fireEvent.click(screen.getByRole("button", { name: "Reload current policy settings" }));
      }
      await ready();
      expect(apiFetchMock.mock.calls.filter(([, init]) => init?.method === "PUT")).toHaveLength(1);
      expect(
        apiFetchMock.mock.calls.filter(([path, init]) => path === base && !init?.method).length,
      ).toBeGreaterThanOrEqual(3);
      expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(true);
    },
  );

  it("retains a partial dirty draft on a completed outside publication and explicitly rebases without overwriting unrelated settings", async () => {
    mockApi({ mutation: async () => configurationFixture(4) });
    const original = apiFetchMock.getMockImplementation()!;
    let current = configurationFixture();
    apiFetchMock.mockImplementation((path: string, init?: RequestInit) =>
      path === base && !init?.method ? Promise.resolve(current) : original(path, init),
    );
    renderPage();
    await edit();
    fireEvent.change(screen.getByLabelText("Publication note (optional)"), {
      target: { value: "Retain my reviewed partial change" },
    });
    let operation!: PolicyPublicationOperation;
    act(() => {
      operation = publicationActions.begin("project-a", sessionGeneration())!;
    });
    current = configurationFixture(3);
    current.policies[2].severity = "medium";
    act(() => publicationActions.complete(operation, "confirmed", false));
    expect(await screen.findByText("Unpublished draft retained for review")).toBeInTheDocument();
    expect(screen.getByLabelText("Enabled: Anonymous SharePoint access")).not.toBeChecked();
    expect(screen.getByLabelText("Publication note (optional)")).toHaveValue(
      "Retain my reviewed partial change",
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Review retained draft against current revision" }),
    );
    expect(screen.getByRole("dialog")).toHaveTextContent(
      "Only the following original partial changes are retained",
    );
    fireEvent.click(screen.getByRole("button", { name: "Retain partial draft on current revision" }));
    await ready();
    expect(screen.getByLabelText("Severity: SMB write capability observed")).toHaveValue("medium");
    fireEvent.click(screen.getByRole("button", { name: "Review policy publication" }));
    confirm();
    await screen.findByText("Current revision 4");
    const [, init] = apiFetchMock.mock.calls.find(([, init]) => init?.method === "PUT")!;
    expect(JSON.parse(init.body as string)).toEqual({
      expected_revision: 3,
      note: "Retain my reviewed partial change",
      policies: [{ id: "sharepoint.anonymous_access", enabled: false }],
    });
  });

  it("does not silently substitute defaults when stored configuration is unavailable or malformed", async () => {
    mockApi();
    const original = apiFetchMock.getMockImplementation()!;
    apiFetchMock.mockImplementation((path: string, init?: RequestInit) =>
      path === base ? Promise.resolve({}) : original(path, init),
    );
    renderPage();
    expect(await screen.findByText("Policy configuration unavailable")).toBeInTheDocument();
    expect(screen.queryByText("Current revision 0")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Minimum observed SMB write capabilities")).not.toBeInTheDocument();
  });
});
function confirmIfPresent() {
  const button = screen.queryByRole("button", { name: "Confirm policy publication" });
  if (button) fireEvent.click(button);
}
