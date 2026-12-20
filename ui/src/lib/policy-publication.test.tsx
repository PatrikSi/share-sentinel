import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import {
  NotificationDisclosureProvider,
  useNotificationDisclosure,
} from "@/lib/notification-disclosure";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  markSessionAnonymous,
  markSessionAuthenticated,
  sessionGeneration,
  type SessionUser,
} from "@/lib/auth";
import {
  PolicyPublicationProvider,
  usePolicyPublication,
  type PolicyPublicationOperation,
} from "@/lib/policy-publication";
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
let actions!: ReturnType<typeof usePolicyPublication>;
function Observer() {
  actions = usePolicyPublication();
  return (
    <output aria-label="Publication metadata">
      {JSON.stringify({ busy: actions.busy, outcome: actions.outcome })}
    </output>
  );
}
describe("bounded policy publication handoff", () => {
  beforeEach(() => {
    markSessionAuthenticated(user);
    localStorage.clear();
    sessionStorage.clear();
  });
  afterEach(() => markSessionAnonymous());
  it.each(["uncertain", "rejected"] as const)(
    "retains one %s operation/outcome, serializes across projects and keeps the outcome after notice acknowledgement",
    (status) => {
      render(
        <MemoryRouter>
          <PolicyPublicationProvider>
            <Observer />
          </PolicyPublicationProvider>
        </MemoryRouter>,
      );
      let operation!: PolicyPublicationOperation;
      act(() => {
        operation = actions.begin("project-a", sessionGeneration())!;
      });
      expect(actions.begin("project-b", sessionGeneration())).toBeNull();
      expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(false);
      act(() => actions.complete(operation, status, true));
      expect(
        screen.getByRole("complementary", { name: "Policy publication outcome" }),
      ).toBeInTheDocument();
      expect(screen.getByRole("link", { name: "Open project policy settings" })).toHaveAttribute(
        "href",
        "/projects/project-a/policies",
      );
      fireEvent.click(screen.getByRole("button", { name: "Dismiss publication notice" }));
      expect(actions.outcome).toEqual({ projectId: "project-a", sequence: 1, status });
      if (status === "rejected")
        expect(screen.queryByText(/server may have applied/)).not.toBeInTheDocument();
      expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(true);
      expect(localStorage.length).toBe(0);
      expect(sessionStorage.length).toBe(0);
    },
  );
  it("clears identity/profile boundaries and rejects a prior actor's late outcome even after same-user relogin", () => {
    render(
      <MemoryRouter>
        <PolicyPublicationProvider>
          <Observer />
        </PolicyPublicationProvider>
      </MemoryRouter>,
    );
    const original = actions;
    let old!: PolicyPublicationOperation;
    act(() => {
      old = actions.begin("project-a", sessionGeneration())!;
    });
    act(() => {
      markSessionAnonymous();
      markSessionAuthenticated(user);
    });
    expect(actions.busy).toBe(false);
    expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(true);
    act(() => original.complete(old, "confirmed", true));
    expect(actions.outcome).toBeNull();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    let next!: PolicyPublicationOperation;
    act(() => {
      next = actions.begin("project-b", sessionGeneration())!;
    });
    act(() => markSessionAuthenticated({ ...user, is_sysadmin: true }));
    act(() => actions.complete(next, "confirmed", true));
    expect(actions.outcome).toBeNull();
    expect(actions.busy).toBe(false);
  });
  it("keeps focus in an unfinished notification secret when a later policy outcome arrives", async () => {
    let notification!: ReturnType<typeof useNotificationDisclosure>;
    function Both() {
      notification = useNotificationDisclosure();
      return <Observer />;
    }
    render(
      <MemoryRouter>
        <NotificationDisclosureProvider>
          <PolicyPublicationProvider>
            <Both />
          </PolicyPublicationProvider>
        </NotificationDisclosureProvider>
      </MemoryRouter>,
    );
    act(() => {
      const operation = notification.begin("project-a", sessionGeneration())!;
      notification.disclose(operation, {
        projectName: "Project A",
        destinationId: "destination-a",
        destinationLabel: "Operations webhook",
        secret: "Synthetic_Not_Actual_Signing_Secret_For_Test_123456789",
      });
      notification.finish(operation);
    });
    const secret = screen.getByRole("dialog", { name: "Save webhook signing secret" });
    await waitFor(() => expect(secret.contains(document.activeElement)).toBe(true));
    act(() => {
      const operation = actions.begin("project-b", sessionGeneration())!;
      actions.complete(operation, "confirmed", true);
    });
    expect(
      screen.getByRole("complementary", { name: "Policy publication outcome" }),
    ).toBeInTheDocument();
    expect(screen.getAllByRole("dialog")).toEqual([secret]);
    await waitFor(() => expect(secret.contains(document.activeElement)).toBe(true));
  });
});
