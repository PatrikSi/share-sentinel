import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { markSessionAnonymous, markSessionAuthenticated, type SessionUser } from "@/lib/auth";
import { DashboardWorkspaceProvider } from "@/lib/dashboard-workspace";
import { NotificationDisclosureProvider } from "@/lib/notification-disclosure";
import { ProjectNotificationsPage } from "@/pages/project-notifications-page";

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
const base = "/projects/project-a/notifications";
const timestamp = "2026-12-20T12:00:00Z";
const status = {
  encryption_configured: true,
  webhook_configured: true,
  email_configured: false,
  dispatcher_healthy: false,
  dispatcher_last_seen_at: null,
  history_days: 30,
  delivery_counts: {},
  semantics: "at_least_once",
  max_event_age_days: 7,
};
const destination = {
  id: "destination-a",
  label: "Operations webhook",
  kind: "webhook",
  target_hint: "https://approved.example",
  enabled: true,
  revision: 3,
  created_at: timestamp,
  updated_at: timestamp,
};
const delivery = {
  id: "delivery-a",
  event_id: "event-a",
  destination_id: destination.id,
  destination_label: destination.label,
  kind: "finding.created",
  state: "dead",
  attempts: 8,
  redrives: 0,
  revision: 4,
  next_attempt_at: timestamp,
  last_error_code: "REMOTE_REJECTED",
  created_at: timestamp,
  finished_at: timestamp,
};
const signingSecret = "SyntheticSigningSecretForTestsOnly_1234567890";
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
      <button onClick={() => navigate("/projects/project-b/notifications")}>Open project B</button>
      <button onClick={() => navigate("/projects/project-a/notifications")}>Return project A</button>
    </>
  );
}
function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/projects/project-a/notifications"]}>
      <NotificationDisclosureProvider>
        <DashboardWorkspaceProvider>
          <Navigation />
          <Routes>
            <Route path="/projects/:projectId/notifications" element={<ProjectNotificationsPage />} />
          </Routes>
        </DashboardWorkspaceProvider>
      </NotificationDisclosureProvider>
    </MemoryRouter>,
  );
}
function mockApi(
  options: {
    role?: string;
    destinations?: unknown[];
    history?: Record<string, unknown>;
    mutation?: (path: string, init: RequestInit) => Promise<unknown>;
  } = {},
) {
  apiFetchMock.mockImplementation(async (path: string, init: RequestInit = {}) => {
    if (init.method)
      return options.mutation ? options.mutation(path, init) : { ...destination, revision: 4 };
    if (path === "/projects")
      return [
        { id: "project-a", name: "Project A" },
        { id: "project-b", name: "Project B" },
      ];
    if (path.endsWith("/my-role")) return { role: options.role || "admin" };
    if (path.endsWith("/status")) return status;
    if (path.endsWith("/destinations"))
      return { items: options.destinations ?? [destination], limit: 20 };
    if (path.includes("/deliveries?")) return options.history || { items: [], next_cursor: null };
    throw new Error(`Unexpected request ${path}`);
  });
}
async function ready() {
  await waitFor(() => expect(screen.getByRole("button", { name: "Add destination" })).toBeEnabled());
}
async function fillNewDestination() {
  await ready();
  fireEvent.click(screen.getByRole("button", { name: "Add destination" }));
  fireEvent.change(screen.getByLabelText("Destination label"), {
    target: { value: "New webhook" },
  });
  fireEvent.change(screen.getByLabelText("Webhook URL"), {
    target: { value: "https://approved.example/private-path?key=synthetic" },
  });
}

describe("Project notification management", () => {
  beforeEach(() => {
    apiFetchMock.mockReset();
    markSessionAuthenticated(user);
  });
  afterEach(() => {
    markSessionAnonymous();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it.each(["viewer", "operator"])(
    "does not request private configuration or expose writes to a %s",
    async (role) => {
      mockApi({ role });
      renderPage();
      expect(await screen.findByText("Project administrator required")).toBeInTheDocument();
      expect(
        apiFetchMock.mock.calls.every(([path]) => path === "/projects" || path.endsWith("/my-role")),
      ).toBe(true);
      expect(screen.queryByRole("button", { name: "Add destination" })).not.toBeInTheDocument();
    },
  );

  it("recovers an unavailable permission check without exposing writes while it is unknown", async () => {
    mockApi();
    const original = apiFetchMock.getMockImplementation()!;
    let attempts = 0;
    apiFetchMock.mockImplementation((path: string, init?: RequestInit) =>
      path.endsWith("/my-role") && attempts++ === 0
        ? Promise.reject(new Error("Permission service unavailable"))
        : original(path, init),
    );
    renderPage();
    fireEvent.click(
      await screen.findByRole("button", {
        name: "Retry notification permissions",
      }),
    );
    expect(screen.queryByRole("button", { name: "Add destination" })).not.toBeInTheDocument();
    await ready();
    expect(attempts).toBe(2);
    expect(screen.getByText("Dispatcher: No current heartbeat")).toBeInTheDocument();
  });

  it("withdraws all displayed private data and drafts after a fresh history denial, then requires fresh admission", async () => {
    mockApi({ history: { items: [delivery], next_cursor: null } });
    renderPage();
    await fillNewDestination();
    const original = apiFetchMock.getMockImplementation()!;
    let denied = true;
    apiFetchMock.mockImplementation((path: string, init?: RequestInit) =>
      path.includes("/deliveries?") && denied
        ? Promise.reject(Object.assign(new Error("Access denied"), { status: 403 }))
        : original(path, init),
    );
    fireEvent.change(screen.getByLabelText("Delivery state"), {
      target: { value: "dead" },
    });
    expect(await screen.findByText("Notification permissions unavailable")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: destination.label })).not.toBeInTheDocument();
    expect(screen.queryByText(delivery.id)).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Webhook URL")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Notification health")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add destination" })).not.toBeInTheDocument();
    denied = false;
    fireEvent.click(screen.getByRole("button", { name: "Retry notification permissions" }));
    await ready();
    expect(apiFetchMock.mock.calls.filter(([path]) => path.endsWith("/my-role"))).toHaveLength(2);
    expect(screen.queryByLabelText("Webhook URL")).not.toBeInTheDocument();
  });

  it.each([
    ["/status", 401],
    ["/destinations", 404],
    ["/deliveries?", 403],
  ] as const)(
    "withdraws admission on a polled %s denial and rejects late sibling data",
    async (deniedPath, statusCode) => {
      vi.useFakeTimers();
      vi.spyOn(Math, "random").mockReturnValue(0.5);
      vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
      vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
      mockApi();
      const original = apiFetchMock.getMockImplementation()!;
      const pending = deferred<unknown>();
      let polling = false;
      apiFetchMock.mockImplementation((path: string, init?: RequestInit) => {
        if (path.startsWith(base) && !init?.method) {
          if (polling)
            return path.includes(deniedPath)
              ? Promise.reject(
                  Object.assign(new Error("Access unavailable"), {
                    status: statusCode,
                  }),
                )
              : pending.promise;
          if (path.endsWith("/status"))
            return Promise.resolve({
              ...status,
              delivery_counts: { pending: 1 },
            });
        }
        return original(path, init);
      });
      renderPage();
      await act(async () => undefined);
      expect(screen.getByRole("button", { name: "Add destination" })).toBeEnabled();
      polling = true;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(15_000);
      });
      expect(screen.getByText("Notification permissions unavailable")).toBeInTheDocument();
      await act(async () => pending.resolve({ ...status, items: [destination], next_cursor: null }));
      expect(screen.queryByRole("heading", { name: destination.label })).not.toBeInTheDocument();
      expect(screen.queryByLabelText("Notification health")).not.toBeInTheDocument();
      const requests = apiFetchMock.mock.calls.length;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(60_000);
      });
      expect(apiFetchMock.mock.calls).toHaveLength(requests);
    },
  );

  it("ignores an obsolete project's denied read after navigation", async () => {
    mockApi();
    const original = apiFetchMock.getMockImplementation()!;
    const pending = deferred<unknown>();
    apiFetchMock.mockImplementation((path: string, init?: RequestInit) =>
      path.startsWith(base) && path.includes("/deliveries?") && path.includes("state=dead")
        ? pending.promise
        : original(path, init),
    );
    renderPage();
    await ready();
    fireEvent.change(screen.getByLabelText("Delivery state"), {
      target: { value: "dead" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Open project B" }));
    await ready();
    await act(async () =>
      pending.reject(Object.assign(new Error("Old project denied"), { status: 403 })),
    );
    expect(screen.getByRole("heading", { name: destination.label })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add destination" })).toBeEnabled();
    expect(screen.queryByText("Notification permissions unavailable")).not.toBeInTheDocument();
  });

  it("shows a one-time secret before a failed refresh and prevents duplicate creation", async () => {
    const pending = deferred<unknown>();
    mockApi({ mutation: () => pending.promise });
    const original = apiFetchMock.getMockImplementation()!;
    let statusReads = 0;
    apiFetchMock.mockImplementation((path: string, init?: RequestInit) =>
      path.endsWith("/status") && ++statusReads > 1
        ? Promise.reject(new Error("Health refresh unavailable"))
        : original(path, init),
    );
    renderPage();
    await fillNewDestination();
    const create = screen.getByRole("button", { name: "Create destination" });
    fireEvent.click(create);
    fireEvent.click(create);
    expect(apiFetchMock.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
    await act(async () =>
      pending.resolve({
        ...destination,
        id: "new-destination",
        label: "New webhook",
        signing_secret: signingSecret,
      }),
    );
    const modal = within(screen.getByRole("dialog", { name: "Save webhook signing secret" }));
    expect(modal.getByLabelText("Webhook signing secret")).toHaveValue(signingSecret);
    expect(modal.getByText("project-a", { exact: true })).toBeInTheDocument();
    expect(screen.getByText(/The change was confirmed, but the refreshed/)).toBeInTheDocument();
    expect(
      screen.queryByText("https://approved.example/private-path?key=synthetic"),
    ).not.toBeInTheDocument();
  });

  it("delivers an old project's delayed secret after navigation without overwriting the new project", async () => {
    const pending = deferred<unknown>();
    mockApi({ mutation: () => pending.promise });
    renderPage();
    await fillNewDestination();
    fireEvent.click(screen.getByRole("button", { name: "Create destination" }));
    fireEvent.click(screen.getByRole("button", { name: "Open project B" }));
    await waitFor(() =>
      expect(
        apiFetchMock.mock.calls.some(([path]) => path === "/projects/project-b/notifications/status"),
      ).toBe(true),
    );
    expect(screen.getByRole("button", { name: "Add destination" })).toBeDisabled();
    const priorReads = apiFetchMock.mock.calls.filter(
      ([path, init]) => path.startsWith(base) && !init?.method,
    ).length;
    await act(async () =>
      pending.resolve({
        ...destination,
        label: "New webhook",
        signing_secret: signingSecret,
      }),
    );
    const modal = within(screen.getByRole("dialog", { name: "Save webhook signing secret" }));
    expect(modal.getByText("project-a", { exact: true })).toBeInTheDocument();
    expect(modal.getByLabelText("Webhook signing secret")).toHaveValue(signingSecret);
    expect(
      apiFetchMock.mock.calls.filter(([path, init]) => path.startsWith(base) && !init?.method),
    ).toHaveLength(priorReads);
    fireEvent.click(modal.getByLabelText("I saved this signing secret securely"));
    fireEvent.click(modal.getByRole("button", { name: "Done" }));
    await ready();
    expect(screen.getByText(/Project B · Destinations/)).toBeInTheDocument();
  });

  it("confirms exact destination revisions and requires a fresh reload after conflict", async () => {
    mockApi({
      mutation: async () => {
        throw Object.assign(new Error("Destination changed"), { status: 409 });
      },
    });
    renderPage();
    await ready();
    fireEvent.click(screen.getByRole("button", { name: "Disable Operations webhook" }));
    expect(screen.getByRole("dialog")).toHaveTextContent("revision 3");
    expect(screen.getByRole("dialog")).toHaveTextContent(
      "A send already in flight may have reached the recipient",
    );
    fireEvent.click(screen.getByRole("button", { name: "Confirm destination change" }));
    expect(
      await screen.findByText(/Destination changed. Reload current configuration/),
    ).toBeInTheDocument();
    const patches = () => apiFetchMock.mock.calls.filter(([, init]) => init?.method === "PATCH");
    expect(JSON.parse(patches()[0][1].body as string)).toEqual({
      expected_revision: 3,
      enabled: false,
    });
    expect(screen.getByRole("button", { name: "Add destination" })).toBeDisabled();
    fireEvent.click(
      screen.getByRole("button", {
        name: "Reload current configuration and history",
      }),
    );
    await ready();
    expect(patches()).toHaveLength(1);
    expect(screen.getByText(/Current configuration and delivery history reloaded/)).toBeInTheDocument();
  });

  it.each(["success", "uncertain"])(
    "revalidates a returned-to project after an older view's %s write outcome",
    async (outcome) => {
      const pending = deferred<unknown>();
      mockApi({ mutation: () => pending.promise });
      renderPage();
      await fillNewDestination();
      fireEvent.click(screen.getByRole("button", { name: "Create destination" }));
      fireEvent.click(screen.getByRole("button", { name: "Open project B" }));
      await waitFor(() =>
        expect(
          apiFetchMock.mock.calls.some(([path]) => path === "/projects/project-b/notifications/status"),
        ).toBe(true),
      );
      fireEvent.click(screen.getByRole("button", { name: "Return project A" }));
      const reads = () =>
        apiFetchMock.mock.calls.filter(
          ([path, init]) => path === `${base}/destinations` && !init?.method,
        ).length;
      await waitFor(() => expect(reads()).toBe(2));
      if (outcome === "success")
        await act(async () =>
          pending.resolve({
            ...destination,
            id: "created-a",
            label: "New webhook",
            signing_secret: signingSecret,
          }),
        );
      else await act(async () => pending.reject(new Error("Acknowledgement lost")));
      await waitFor(() => expect(reads()).toBe(3));
      expect(apiFetchMock.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
      if (outcome === "success")
        expect(screen.getByRole("dialog", { name: "Save webhook signing secret" })).toBeInTheDocument();
      else
        expect(
          screen.getByRole("dialog", {
            name: "Notification change needs review",
          }),
        ).toBeInTheDocument();
    },
  );

  it("does not retry an ambiguous create and guides explicit secret recovery", async () => {
    mockApi({
      mutation: async () => {
        throw new Error("Connection lost after request");
      },
    });
    renderPage();
    await fillNewDestination();
    fireEvent.click(screen.getByRole("button", { name: "Create destination" }));
    expect(await screen.findByText(/The server may have applied the change/)).toHaveTextContent(
      "explicitly rotate this webhook's secret",
    );
    expect(screen.queryByRole("button", { name: "Create destination" })).not.toBeInTheDocument();
    expect(apiFetchMock.mock.calls.filter(([, init]) => init?.method)).toHaveLength(1);
  });

  it("rejects a credential-bearing or non-HTTPS webhook draft without sending it", async () => {
    mockApi();
    renderPage();
    await fillNewDestination();
    fireEvent.change(screen.getByLabelText("Webhook URL"), {
      target: { value: "https://username:synthetic@approved.example/" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create destination" }));
    expect(
      screen.getByText(/Use an HTTPS webhook URL without embedded credentials/),
    ).toBeInTheDocument();
    expect(apiFetchMock.mock.calls.some(([, init]) => init?.method)).toBe(false);
    fireEvent.change(screen.getByLabelText("Webhook URL"), {
      target: { value: "http://approved.example/" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create destination" }));
    expect(apiFetchMock.mock.calls.some(([, init]) => init?.method)).toBe(false);
  });

  it("withdraws prior configuration after a fresh permission denial", async () => {
    mockApi();
    const original = apiFetchMock.getMockImplementation()!;
    let revoked = false;
    apiFetchMock.mockImplementation((path: string, init?: RequestInit) =>
      path.endsWith("/my-role") && revoked ? Promise.resolve({ role: "viewer" }) : original(path, init),
    );
    renderPage();
    await ready();
    expect(screen.getByRole("heading", { name: destination.label })).toBeInTheDocument();
    revoked = true;
    fireEvent.click(
      screen.getByRole("button", {
        name: "Reload current configuration and history",
      }),
    );
    expect(await screen.findByText("Project administrator required")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: destination.label })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Disable Operations/ })).not.toBeInTheDocument();
    expect(apiFetchMock.mock.calls.some(([, init]) => init?.method)).toBe(false);
  });

  it("keeps creation disabled for unconfigured transports and malformed health", async () => {
    mockApi();
    const original = apiFetchMock.getMockImplementation()!;
    let malformed = false;
    apiFetchMock.mockImplementation((path: string, init?: RequestInit) =>
      path.endsWith("/status")
        ? Promise.resolve(
            malformed
              ? { wrong: true }
              : {
                  ...status,
                  encryption_configured: false,
                  webhook_configured: false,
                },
          )
        : original(path, init),
    );
    renderPage();
    await ready();
    fireEvent.click(screen.getByRole("button", { name: "Add destination" }));
    expect(screen.getByRole("button", { name: "Create destination" })).toBeDisabled();
    expect(screen.getByText(/An operator must configure encryption/)).toBeInTheDocument();
    malformed = true;
    fireEvent.click(
      screen.getByRole("button", {
        name: "Reload current configuration and history",
      }),
    );
    expect(await screen.findByText("Notification health unavailable")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add destination" })).toBeDisabled();
    expect(screen.queryByText("Dispatcher: Heartbeat current")).not.toBeInTheDocument();
  });

  it("keeps filter/cursor reads bounded and redrives only the reviewed delivery revision", async () => {
    mockApi({
      history: { items: [delivery], next_cursor: "second-page" },
      mutation: async () => ({
        id: delivery.id,
        state: "retry",
        revision: 5,
        redrives: 1,
      }),
    });
    renderPage();
    await ready();
    const configurationReads = () =>
      apiFetchMock.mock.calls.filter(
        ([path]) => path.endsWith("/status") || path.endsWith("/destinations"),
      ).length;
    expect(configurationReads()).toBe(2);
    fireEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() =>
      expect(apiFetchMock.mock.calls.some(([path]) => path.includes("cursor=second-page"))).toBe(true),
    );
    fireEvent.change(screen.getByLabelText("Delivery state"), {
      target: { value: "dead" },
    });
    await waitFor(() =>
      expect(
        apiFetchMock.mock.calls.some(
          ([path]) => path.includes("state=dead") && !path.includes("cursor="),
        ),
      ).toBe(true),
    );
    expect(configurationReads()).toBe(2);
    await ready();
    fireEvent.click(screen.getByRole("button", { name: "Review redrive" }));
    expect(screen.getByRole("dialog")).toHaveTextContent("can duplicate an external notification");
    fireEvent.click(screen.getByRole("button", { name: "Confirm redrive" }));
    expect(await screen.findByText(/Redrive accepted/)).toHaveTextContent("not a delivery confirmation");
    const [path, init] = apiFetchMock.mock.calls.find(([, init]) => init?.method === "POST")!;
    expect(path).toBe(`${base}/deliveries/${delivery.id}/redrive`);
    expect(JSON.parse(init.body as string)).toEqual({ expected_revision: 4 });
  });

  it("settles the final history read before stopping completed-work polling", async () => {
    vi.useFakeTimers();
    vi.spyOn(Math, "random").mockReturnValue(0.5);
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(true);
    mockApi();
    const original = apiFetchMock.getMockImplementation()!;
    const pending = deferred<unknown>();
    let terminal = false;
    apiFetchMock.mockImplementation((path: string, init?: RequestInit) => {
      if (path.endsWith("/status"))
        return Promise.resolve({
          ...status,
          delivery_counts: terminal ? { delivered: 1 } : { pending: 1 },
        });
      if (path.includes("/deliveries?"))
        return terminal
          ? pending.promise
          : Promise.resolve({
              items: [{ ...delivery, state: "pending", finished_at: null }],
              next_cursor: null,
            });
      return original(path, init);
    });
    renderPage();
    await act(async () => undefined);
    expect(screen.getByRole("button", { name: "Add destination" })).toBeEnabled();
    terminal = true;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15_000);
    });
    const historyReads = () => apiFetchMock.mock.calls.filter(([path]) => path.includes("/deliveries?"));
    expect(historyReads()).toHaveLength(2);
    expect(historyReads()[1][1].signal.aborted).toBe(false);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(historyReads()).toHaveLength(2);
    await act(async () =>
      pending.resolve({
        items: [{ ...delivery, state: "delivered" }],
        next_cursor: null,
      }),
    );
    expect(screen.getByRole("cell", { name: "delivered" })).toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    expect(historyReads()).toHaveLength(2);
  });
});
