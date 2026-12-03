import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { AccountPage } from "@/pages/account-page";
import { securityChangeMessage } from "@/pages/login-page";

const { fetchMock, anonymousMock } = vi.hoisted(() => ({ fetchMock: vi.fn(), anonymousMock: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiFetch: fetchMock }));
vi.mock("@/lib/auth", () => ({ markSessionAnonymous: anonymousMock }));

function LoginDestination() {
  return <p>{securityChangeMessage(anonymousMock.mock.calls.at(-1)?.[0] || null)}</p>;
}
function renderPage() {
  return render(<MemoryRouter initialEntries={["/account"]}><Routes><Route path="/account" element={<AccountPage />} /><Route path="/" element={<LoginDestination />} /></Routes></MemoryRouter>);
}

describe("Account session invalidation", () => {
  beforeEach(() => { fetchMock.mockReset(); anonymousMock.mockReset(); });

  it("submits a password change once and returns to sign-in after all sessions are revoked", async () => {
    let finish!: (value: unknown) => void;
    fetchMock.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
    renderPage();
    fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "old-password" } });
    fireEvent.change(screen.getByLabelText("New password"), { target: { value: "new-password" } });
    fireEvent.change(screen.getByLabelText("Confirm new password"), { target: { value: "new-password" } });
    const form = screen.getByRole("button", { name: "Update password" }).closest("form")!;
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(screen.getByRole("button", { name: "Revoke all sessions" })).toBeDisabled();
    await act(async () => finish({ ok: true }));
    expect(await screen.findByText(/Sign in with your new password/)).toBeInTheDocument();
    expect(anonymousMock).toHaveBeenCalledOnce();
  });

  it("explains current-browser revocation and leaves the authenticated workspace on success", async () => {
    fetchMock.mockResolvedValue({ ok: true, revoked_sessions: 3 });
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Revoke all sessions" }));
    const dialog = within(screen.getByRole("dialog", { name: "Revoke every active session?" }));
    expect(dialog.getByText(/Subsequent authenticated requests require sign-in again/)).toBeInTheDocument();
    fireEvent.click(dialog.getByRole("button", { name: "Revoke all sessions" }));
    expect(await screen.findByText(/All sessions were revoked, including this browser/)).toBeInTheDocument();
    expect(anonymousMock).toHaveBeenCalledOnce();
  });

  it("keeps recovery controls available when revocation is not confirmed", async () => {
    fetchMock.mockRejectedValue(new Error("The server may have completed the POST request; inspect current state before retrying."));
    renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Revoke all sessions" }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Revoke all sessions" }));
    expect(await screen.findByText(/The server may have completed/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: "Revoke all sessions" })).toBeEnabled());
    expect(anonymousMock).not.toHaveBeenCalled();
  });
});
