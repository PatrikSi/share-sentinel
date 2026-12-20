import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "@/App";
import { markSessionAuthenticated, resetSession, type SessionUser } from "@/lib/auth";

const user: SessionUser = {
  id: "user-1", email: "synthetic@example.com", is_active: true, is_sysadmin: true,
  is_approved: true, approved_at: null, approved_by_user_id: null, ui_theme: "system",
};

describe("Account security handoff through the application shell", () => {
  beforeEach(() => {
    vi.stubGlobal("matchMedia", vi.fn().mockReturnValue({ matches: false }));
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const path = new URL(String(input), "http://localhost").pathname;
      const body = path === "/api/auth/me" ? user
        : path === "/api/projects" ? []
          : path === "/api/auth/registration-settings" ? { allow_self_registration: false, sso_enabled: false }
            : { ok: true, revoked_sessions: 1 };
      return new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
    }));
    markSessionAuthenticated(user);
  });

  afterEach(() => { resetSession(); vi.unstubAllGlobals(); });

  it("retains the logout-all confirmation when anonymous routing remounts the login page", async () => {
    render(<MemoryRouter initialEntries={["/account"]}><App /></MemoryRouter>);
    fireEvent.click(await screen.findByRole("button", { name: "Revoke all sessions" }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Revoke all sessions" }));
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.getByText("All sessions were revoked, including this browser. Sign in again to continue.")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Account Security" })).not.toBeInTheDocument();
  });

  it("retains the password-change confirmation when anonymous routing remounts the login page", async () => {
    render(<MemoryRouter initialEntries={["/account"]}><App /></MemoryRouter>);
    fireEvent.change(await screen.findByLabelText("Current password"), { target: { value: "old-password" } });
    fireEvent.change(screen.getByLabelText("New password"), { target: { value: "new-password" } });
    fireEvent.change(screen.getByLabelText("Confirm new password"), { target: { value: "new-password" } });
    fireEvent.click(screen.getByRole("button", { name: "Update password" }));
    await waitFor(() => expect(screen.getByRole("heading", { name: "Sign in" })).toBeInTheDocument());
    expect(screen.getByText("Your password was updated and all sessions were revoked. Sign in with your new password to continue.")).toBeInTheDocument();
  });
});
