import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  markSessionAnonymous,
  markSessionAuthenticated,
  sessionGeneration,
  type SessionUser,
} from "@/lib/auth";
import {
  NotificationDisclosureProvider,
  useNotificationDisclosure,
  type NotificationOperation,
} from "@/lib/notification-disclosure";

const user: SessionUser = {
  id: "reader-a",
  email: "reader@example.test",
  is_active: true,
  is_sysadmin: true,
  is_approved: true,
  approved_at: null,
  approved_by_user_id: null,
  ui_theme: "system",
};
const secret = "SyntheticSigningSecretForTestsOnly_1234567890";
let actions!: ReturnType<typeof useNotificationDisclosure>;
function View() {
  actions = useNotificationDisclosure();
  const navigate = useNavigate();
  return (
    <>
      <button disabled={actions.busy} onClick={() => undefined}>
        Start another notification change
      </button>
      <button onClick={() => navigate("/other")}>Navigate elsewhere</button>
    </>
  );
}
function renderProvider() {
  return render(
    <MemoryRouter initialEntries={["/origin"]}>
      <NotificationDisclosureProvider>
        <Routes>
          <Route path="/origin" element={<View />} />
          <Route
            path="/other"
            element={
              <>
                <p>Another route</p>
                <View />
              </>
            }
          />
        </Routes>
      </NotificationDisclosureProvider>
    </MemoryRouter>,
  );
}
function begin(): NotificationOperation {
  let operation!: NotificationOperation;
  act(() => {
    operation = actions.begin("project-a", sessionGeneration())!;
  });
  return operation;
}
function show(operation: NotificationOperation) {
  act(() => {
    actions.disclose(operation, {
      projectName: "Project A",
      destinationId: "destination-a",
      destinationLabel: "Operations webhook",
      secret,
    });
    actions.finish(operation);
  });
}

describe("one-time notification signing secret", () => {
  beforeEach(() => {
    markSessionAuthenticated(user);
    localStorage.clear();
    sessionStorage.clear();
  });
  afterEach(() => markSessionAnonymous());

  it("keeps legacy copy selection inside the active modal focus boundary", () => {
    const previous = Object.getOwnPropertyDescriptor(document, "execCommand");
    const copy = vi.fn(() => {
      const input = screen.getByLabelText("Webhook signing secret") as HTMLInputElement;
      expect(document.activeElement).toBe(input);
      expect(input.selectionStart).toBe(0);
      expect(input.selectionEnd).toBe(secret.length);
      return true;
    });
    Object.defineProperty(document, "execCommand", {
      configurable: true,
      value: copy,
    });
    try {
      renderProvider();
      show(begin());
      fireEvent.click(screen.getByRole("button", { name: "Copy signing secret" }));
      expect(copy).toHaveBeenCalledWith("copy");
      expect(
        screen.getByText("Secret copied. Save it securely before acknowledging."),
      ).toBeInTheDocument();
    } finally {
      if (previous) Object.defineProperty(document, "execCommand", previous);
      else Reflect.deleteProperty(document, "execCommand");
    }
  });

  it("does not report an earlier clipboard completion as a new secret's successful copy", async () => {
    const previous = Object.getOwnPropertyDescriptor(navigator, "clipboard");
    let finish!: () => void;
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: {
        writeText: () =>
          new Promise<void>((resolve) => {
            finish = resolve;
          }),
      },
    });
    try {
      renderProvider();
      show(begin());
      fireEvent.click(screen.getByRole("button", { name: "Copy signing secret" }));
      fireEvent.click(screen.getByLabelText("I saved this signing secret securely"));
      fireEvent.click(screen.getByRole("button", { name: "Done" }));
      const next = begin();
      act(() => {
        actions.disclose(next, {
          projectName: "Project A",
          destinationId: "next",
          destinationLabel: "Another webhook",
          secret: `${secret}_new`,
        });
        actions.finish(next);
      });
      await act(async () => finish());
      expect(screen.getByLabelText("Webhook signing secret")).toHaveValue(`${secret}_new`);
      expect(
        screen.queryByText("Secret copied. Save it securely before acknowledging."),
      ).not.toBeInTheDocument();
    } finally {
      if (previous) Object.defineProperty(navigator, "clipboard", previous);
      else Reflect.deleteProperty(navigator, "clipboard");
    }
  });

  it("retains a pending handoff across route unmount and requires acknowledgement or explicit discard", () => {
    renderProvider();
    const operation = begin();
    expect(actions.begin("project-b", sessionGeneration())).toBeNull();
    expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Navigate elsewhere" }));
    expect(screen.getByText("Another route")).toBeInTheDocument();
    show(operation);
    const dialog = within(screen.getByRole("dialog", { name: "Save webhook signing secret" }));
    expect(dialog.getByLabelText("Webhook signing secret")).toHaveValue(secret);
    expect(dialog.getByText("project-a", { exact: true })).toBeInTheDocument();
    expect(dialog.getByRole("button", { name: "Done" })).toBeDisabled();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(dialog.getByText("The secret cannot be shown again")).toBeInTheDocument();
    expect(dialog.getByLabelText("Webhook signing secret")).toHaveValue(secret);
    expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(false);
    fireEvent.click(dialog.getByLabelText("I saved this signing secret securely"));
    expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(true);
    fireEvent.click(dialog.getByRole("button", { name: "Done" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Start another notification change" })).toBeEnabled();
    expect(localStorage.length).toBe(0);
    expect(sessionStorage.length).toBe(0);
  });

  it("withdraws only the denied project's secret and rejects its pending late disclosure", () => {
    renderProvider();
    const operation = begin();
    act(() => actions.withdraw("project-a", sessionGeneration()));
    expect(
      actions.disclose(operation, {
        projectName: "Project A",
        destinationId: "destination-a",
        destinationLabel: "Operations webhook",
        secret,
      }),
    ).toBe(false);
    act(() => actions.finish(operation));
    show(begin());
    act(() => actions.withdraw("project-b", sessionGeneration()));
    expect(screen.getByLabelText("Webhook signing secret")).toHaveValue(secret);
    act(() => actions.withdraw("project-a", sessionGeneration()));
    expect(screen.queryByDisplayValue(secret)).not.toBeInTheDocument();
    expect(
      screen.getByRole("dialog", { name: "Unfinished signing secret cleared" }),
    ).toBeInTheDocument();
    expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(true);
  });

  it("clears the value immediately at a known profile boundary and rejects stale operation handlers", () => {
    renderProvider();
    const oldActions = actions;
    const operation = begin();
    show(operation);
    act(() => markSessionAuthenticated({ ...user, is_sysadmin: false }));
    expect(screen.queryByDisplayValue(secret)).not.toBeInTheDocument();
    expect(
      screen.getByRole("dialog", { name: "Unfinished signing secret cleared" }),
    ).toBeInTheDocument();
    expect(window.dispatchEvent(new Event("beforeunload", { cancelable: true }))).toBe(true);
    expect(oldActions.begin("project-a", operation.generation)).toBeNull();
    expect(
      oldActions.disclose(operation, {
        projectName: "Old project",
        destinationId: "old",
        destinationLabel: "Old destination",
        secret,
      }),
    ).toBe(false);
    expect(screen.queryByText("Old project")).not.toBeInTheDocument();
  });

  it("requires a separate discard action and keeps outcome recovery across navigation", () => {
    renderProvider();
    const operation = begin();
    show(operation);
    fireEvent.click(screen.getByRole("button", { name: "Close dialog" }));
    fireEvent.click(screen.getByRole("button", { name: "Discard secret and close" }));
    expect(screen.queryByDisplayValue(secret)).not.toBeInTheDocument();
    const next = begin();
    fireEvent.click(screen.getByRole("button", { name: "Navigate elsewhere" }));
    act(() => {
      actions.recover(next, "Delivery outcome is unknown. Reload before retrying.");
      actions.finish(next);
    });
    expect(screen.getByRole("dialog", { name: "Notification change needs review" })).toHaveTextContent(
      "Delivery outcome is unknown",
    );
    act(() => {
      markSessionAnonymous();
      markSessionAuthenticated({ ...user, id: "reader-b" });
    });
    expect(
      screen.queryByText("Delivery outcome is unknown. Reload before retrying."),
    ).not.toBeInTheDocument();
  });
});
