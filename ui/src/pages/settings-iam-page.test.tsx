import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SettingsIamPage } from "@/pages/settings-iam-page";

const { fetchMock, pagesMock } = vi.hoisted(() => ({ fetchMock: vi.fn(), pagesMock: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiFetch: fetchMock, apiFetchAllPages: pagesMock }));

describe("User creation submission", () => {
  beforeEach(() => { fetchMock.mockReset(); pagesMock.mockResolvedValue({ items: [], truncated: false }); });

  it("blocks duplicate submissions and separates creation from a failed metadata refresh", async () => {
    let finish!: (value: unknown) => void;
    let created = false;
    fetchMock.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/users" && init?.method === "POST") return new Promise((resolve) => { finish = resolve; });
      if (path.startsWith("/users?")) return { items: [], next_cursor: null };
      if (path === "/settings/projects") return [];
      if (path === "/settings/overview") {
        if (created) throw new Error("Metadata unavailable");
        return { users: { total: 0, active: 0, pending: 0, sysadmins: 0 } };
      }
      if (path === "/auth/security-settings") return { password_min_length: 12 };
      throw new Error(`Unexpected request ${path}`);
    });
    render(<MemoryRouter><SettingsIamPage /></MemoryRouter>);
    fireEvent.click(screen.getByRole("button", { name: "New User" }));
    const form = screen.getByRole("button", { name: "Create User" }).closest("form")!;
    fireEvent.change(screen.getByLabelText("Email"), { target: { value: "new@example.com" } });
    fireEvent.change(screen.getByLabelText("Temporary password"), { target: { value: "example-password" } });
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Creating user…" })).toBeDisabled();
    await waitFor(() => expect(finish).toBeTypeOf("function"));
    created = true;
    await act(async () => finish({ id: "new-user" }));
    expect(await screen.findByText("User created.")).toBeInTheDocument();
    expect(screen.getByText(/The user was created, but administration metadata could not be refreshed/)).toBeInTheDocument();
  });
});
