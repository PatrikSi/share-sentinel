import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Outlet, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SettingsIamUserPage } from "@/pages/settings-iam-user-page";

const { apiFetchAllPagesMock, apiFetchMock } = vi.hoisted(() => ({
  apiFetchAllPagesMock: vi.fn(),
  apiFetchMock: vi.fn(),
}));

vi.mock("@/lib/api", () => ({ apiFetch: apiFetchMock, apiFetchAllPages: apiFetchAllPagesMock }));

const targetUser = {
  id: "11111111-1111-4111-8111-111111111111",
  email: "analyst@example.com",
  is_active: true,
  is_approved: true,
  is_sysadmin: false,
  created_at: "2026-09-01T00:00:00Z",
};

const boundIdentity = {
  id: "22222222-2222-4222-8222-222222222222",
  user_id: targetUser.id,
  user_email: targetUser.email,
  issuer: "https://id.example.com/tenant",
  subject: "immutable-provider-subject",
  email_at_link: targetUser.email,
  created_at: "2026-09-01T01:00:00Z",
  last_login_at: null,
};

function renderPage() {
  const SettingsContext = () => (
    <Outlet
      context={{
        me: { ...targetUser, id: "33333333-3333-4333-8333-333333333333", is_sysadmin: true },
      }}
    />
  );
  return render(
    <MemoryRouter initialEntries={[`/settings/users/${targetUser.id}`]}>
      <Routes>
        <Route element={<SettingsContext />}>
          <Route path="/settings/users/:userId" element={<SettingsIamUserPage />} />
        </Route>
      </Routes>
    </MemoryRouter>,
  );
}

describe("SettingsIamUserPage external identity recovery", () => {
  beforeEach(() => {
    apiFetchMock.mockReset();
    apiFetchAllPagesMock.mockReset();
    apiFetchAllPagesMock.mockResolvedValue({ items: [], truncated: false });
  });

  it("serializes privileged changes while the initial mutation is pending", async () => {
    let finish!: (value: unknown) => void;
    apiFetchMock.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === `/users/${targetUser.id}` && init?.method === "PATCH") return new Promise((resolve) => { finish = resolve; });
      if (path === `/users/${targetUser.id}`) return targetUser;
      if (path === "/settings/projects" || path.endsWith("/external-identities")) return [];
      if (path === "/auth/security-settings") return { password_min_length: 12, sso_enabled: false };
      throw new Error(`Unexpected request ${path}`);
    });
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Grant Sysadmin" }));
    const confirm = within(screen.getByRole("dialog")).getByRole("button", { name: "Grant sysadmin" });
    fireEvent.click(confirm);
    fireEvent.click(confirm);
    expect(apiFetchMock.mock.calls.filter(([, init]) => init?.method === "PATCH")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Refresh" })).toBeDisabled();
    expect(confirm).toBeDisabled();
    await act(async () => finish({ ...targetUser, is_sysadmin: true }));
    expect(await screen.findByRole("button", { name: "Refresh" })).toBeEnabled();
  });

  it("removes stale actionable user details after a failed refresh", async () => {
    let unavailable = false;
    apiFetchMock.mockImplementation(async (path: string) => {
      if (path === `/users/${targetUser.id}`) {
        if (unavailable) throw new Error("User details unavailable");
        return targetUser;
      }
      if (path === "/settings/projects" || path.endsWith("/external-identities")) return [];
      if (path === "/auth/security-settings") return { password_min_length: 12, sso_enabled: false };
      throw new Error(`Unexpected request ${path}`);
    });
    renderPage();
    expect(await screen.findByRole("button", { name: "Grant Sysadmin" })).toBeInTheDocument();
    unavailable = true;
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByRole("button", { name: "Retry user details" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Grant Sysadmin" })).not.toBeInTheDocument();
    expect(screen.getByText(/User details unavailable/)).toBeInTheDocument();
  });

  it("pre-binds and unlinks an exact provider subject with explicit confirmation", async () => {
    const mutations: Array<{ method: string; path: string; body: Record<string, unknown> }> = [];
    apiFetchMock.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === `/users/${targetUser.id}`) return targetUser;
      if (path === "/settings/projects") return [];
      if (path === "/auth/security-settings") {
        return {
          password_min_length: 12,
          password_require_lowercase: true,
          password_require_uppercase: true,
          password_require_number: true,
          password_require_special: false,
          sso_enabled: true,
          sso_display_name: "Company SSO",
          sso_issuer: boundIdentity.issuer,
          sso_allow_email_linking: false,
          sso_auto_provision: false,
        };
      }
      if (path === `/users/${targetUser.id}/external-identities` && !init?.method) return [];
      if (path === `/users/${targetUser.id}/external-identities` && init?.method === "POST") {
        mutations.push({ method: init.method, path, body: JSON.parse(String(init.body)) as Record<string, unknown> });
        return boundIdentity;
      }
      if (path === `/users/${targetUser.id}/external-identities/${boundIdentity.id}` && init?.method === "DELETE") {
        mutations.push({ method: init.method, path, body: JSON.parse(String(init.body)) as Record<string, unknown> });
        return { ok: true };
      }
      throw new Error(`Unexpected request: ${path}`);
    });

    renderPage();

    expect(await screen.findByRole("heading", { name: "Single sign-on identity" })).toBeInTheDocument();
    expect(screen.getByText("Email linking disabled")).toBeInTheDocument();
    expect(screen.getByText("Auto-provision disabled")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Provider subject (sub)"), {
      target: { value: boundIdentity.subject },
    });
    fireEvent.change(screen.getByLabelText("Confirm local account email"), {
      target: { value: targetUser.email },
    });
    fireEvent.click(screen.getByRole("button", { name: "Bind external identity" }));

    expect(await screen.findByText(boundIdentity.subject)).toBeInTheDocument();
    expect(mutations[0]).toMatchObject({
      method: "POST",
      body: {
        subject: boundIdentity.subject,
        confirm_email: targetUser.email,
        expected_issuer: boundIdentity.issuer,
      },
    });

    fireEvent.click(screen.getByRole("button", { name: "Unlink" }));
    const unlinkButton = await screen.findByRole("button", { name: "Unlink and revoke sessions" });
    expect(unlinkButton).toBeDisabled();
    fireEvent.change(screen.getByLabelText(`Type ${targetUser.email} to confirm unlink`), {
      target: { value: targetUser.email },
    });
    expect(unlinkButton).toBeEnabled();
    fireEvent.click(unlinkButton);

    await waitFor(() => expect(mutations).toHaveLength(2));
    expect(mutations[1]).toMatchObject({ method: "DELETE", body: { confirm_email: targetUser.email } });
    expect(await screen.findByText(/existing Share Sentinel sessions were revoked/)).toBeInTheDocument();
  });

  it("keeps a previous-issuer binding while pre-binding the current provider", async () => {
    const previousIdentity = {
      ...boundIdentity,
      id: "44444444-4444-4444-8444-444444444444",
      issuer: "https://previous-id.example.com/tenant",
      subject: "previous-provider-subject",
    };
    apiFetchMock.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === `/users/${targetUser.id}`) return targetUser;
      if (path === "/settings/projects") return [];
      if (path === "/auth/security-settings") {
        return {
          password_min_length: 12,
          password_require_lowercase: true,
          password_require_uppercase: true,
          password_require_number: true,
          password_require_special: false,
          sso_enabled: true,
          sso_display_name: "Company SSO",
          sso_issuer: boundIdentity.issuer,
          sso_allow_email_linking: false,
          sso_auto_provision: false,
        };
      }
      if (path === `/users/${targetUser.id}/external-identities` && !init?.method) {
        return [previousIdentity];
      }
      if (path === `/users/${targetUser.id}/external-identities` && init?.method === "POST") {
        return boundIdentity;
      }
      throw new Error(`Unexpected request: ${path}`);
    });

    renderPage();

    expect(await screen.findByText(previousIdentity.subject)).toBeInTheDocument();
    expect(screen.getByText("Previous provider")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Provider subject (sub)"), {
      target: { value: boundIdentity.subject },
    });
    fireEvent.change(screen.getByLabelText("Confirm local account email"), {
      target: { value: targetUser.email },
    });
    fireEvent.click(screen.getByRole("button", { name: "Bind external identity" }));

    expect(await screen.findByText(boundIdentity.subject)).toBeInTheDocument();
    expect(screen.getByText(previousIdentity.subject)).toBeInTheDocument();
    expect(screen.getByText("Current provider")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Bind external identity" })).not.toBeInTheDocument();
  });
});
