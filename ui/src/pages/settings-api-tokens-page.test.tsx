import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SettingsApiTokensPage } from "@/pages/settings-api-tokens-page";

const { apiFetchMock } = vi.hoisted(() => ({ apiFetchMock: vi.fn() }));

vi.mock("@/lib/api", () => ({ apiFetch: apiFetchMock }));

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, reject, resolve };
}

function tokenRecord(id: string, name: string) {
  return {
    id,
    user_id: "user-1",
    user_email: "owner@example.com",
    project_id: "project-1",
    project_name: "Project One",
    name,
    role: "operator",
    scopes: ["read:projects"],
    last_used_at: null,
    expires_at: "2026-12-01T00:00:00Z",
    created_at: "2026-08-31T00:00:00Z",
    revoked_at: null,
  };
}

describe("SettingsApiTokensPage request ordering", () => {
  beforeEach(() => {
    apiFetchMock.mockReset();
  });

  it("prevents an older inventory response from overwriting a newly issued token", async () => {
    const firstInventory = deferred<{ items: ReturnType<typeof tokenRecord>[]; next_cursor: null }>();
    const issuedToken = tokenRecord("token-new", "New collector token");
    let inventoryCalls = 0;
    const capturedRequest: { signal?: AbortSignal } = {};

    apiFetchMock.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/settings/projects") return [{ id: "project-1", name: "Project One" }];
      if (path === "/settings/api-token-scopes") {
        return { allowed_scopes: ["read:projects"], defaults_by_role: { operator: ["read:projects"] } };
      }
      if (path === "/users?limit=30&is_active=true&is_approved=true") {
        return { items: [{ id: "user-1", email: "owner@example.com" }] };
      }
      if (path === "/settings/api-tokens" && init?.method === "POST") {
        return { token: "secret-value", token_meta: issuedToken };
      }
      if (path === "/settings/api-tokens?limit=100") {
        inventoryCalls += 1;
        if (inventoryCalls === 1) {
          capturedRequest.signal = init?.signal || undefined;
          return firstInventory.promise;
        }
        return { items: [issuedToken], next_cursor: null };
      }
      throw new Error(`Unexpected request: ${path}`);
    });

    render(
      <MemoryRouter>
        <SettingsApiTokensPage />
      </MemoryRouter>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Issue Token" }));
    const issueHeading = await screen.findByRole("heading", { name: "Issue Token" });
    const issuePanel = issueHeading.closest("section");
    expect(issuePanel).not.toBeNull();
    const form = within(issuePanel as HTMLElement);

    await form.findByRole("option", { name: "owner@example.com" });
    fireEvent.change(form.getByRole("combobox", { name: "Owner" }), { target: { value: "user-1" } });
    fireEvent.change(form.getByRole("combobox", { name: "Project" }), { target: { value: "project-1" } });
    fireEvent.click(form.getByRole("button", { name: "Issue Token" }));

    expect(await screen.findByText("New collector token")).toBeInTheDocument();
    expect(capturedRequest.signal?.aborted).toBe(true);
    expect(screen.getByText("secret-value")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Issue Token" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Rotate" })).toBeDisabled();
    fireEvent.click(screen.getByRole("checkbox", { name: "I stored this secret securely." }));
    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.getByRole("button", { name: "Issue Token" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Rotate" })).toBeEnabled();

    await act(async () => {
      firstInventory.resolve({ items: [tokenRecord("token-old", "Old snapshot token")], next_cursor: null });
      await firstInventory.promise;
    });

    await waitFor(() => expect(screen.getByText("New collector token")).toBeInTheDocument());
    expect(screen.queryByText("Old snapshot token")).not.toBeInTheDocument();
    expect(inventoryCalls).toBe(2);
  });

  it("keeps destructive actions disabled when rows belong to an unconfirmed filter", async () => {
    const filteredInventory = deferred<never>();
    const existingToken = tokenRecord("token-existing", "Existing token");

    apiFetchMock.mockImplementation(async (path: string) => {
      if (path === "/settings/projects") return [{ id: "project-1", name: "Project One" }];
      if (path === "/settings/api-token-scopes") {
        return { allowed_scopes: ["read:projects"], defaults_by_role: { operator: ["read:projects"] } };
      }
      if (path === "/users?limit=30&is_active=true&is_approved=true") return { items: [] };
      if (path === "/settings/api-tokens?limit=100") return { items: [existingToken], next_cursor: "old-scope-cursor" };
      if (path === "/settings/api-tokens?limit=100&q=different-scope") return filteredInventory.promise;
      throw new Error(`Unexpected request: ${path}`);
    });

    render(
      <MemoryRouter>
        <SettingsApiTokensPage />
      </MemoryRouter>,
    );

    expect(await screen.findByText("Existing token")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Revoke" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Next" })).toBeEnabled();

    fireEvent.change(screen.getByRole("textbox", { name: "Search" }), { target: { value: "different-scope" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply Filters" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Revoke" })).toBeDisabled());

    await act(async () => {
      filteredInventory.reject(new Error("inventory service timed out"));
      await filteredInventory.promise.catch(() => undefined);
    });

    expect(await screen.findByText(/inventory service timed out/)).toBeInTheDocument();
    expect(screen.getByText("Existing token")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Revoke" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  });

  it("cannot issue a token to an owner hidden by a newer owner search", async () => {
    const posts: Array<Record<string, unknown>> = [];

    apiFetchMock.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === "/settings/projects") return [{ id: "project-1", name: "Project One" }];
      if (path === "/settings/api-token-scopes") {
        return { allowed_scopes: ["read:projects"], defaults_by_role: { operator: ["read:projects"] } };
      }
      if (path === "/users?limit=30&is_active=true&is_approved=true") {
        return { items: [{ id: "user-alice", email: "alice@example.com" }] };
      }
      if (path === "/users?limit=30&is_active=true&is_approved=true&search=bob") {
        return { items: [{ id: "user-bob", email: "bob@example.com" }] };
      }
      if (path === "/settings/api-tokens?limit=100") return { items: [], next_cursor: null };
      if (path === "/settings/api-tokens" && init?.method === "POST") {
        posts.push(JSON.parse(String(init.body)) as Record<string, unknown>);
        return { token: "secret-value", token_meta: tokenRecord("token-bob", "Bob token") };
      }
      throw new Error(`Unexpected request: ${path}`);
    });

    render(
      <MemoryRouter>
        <SettingsApiTokensPage />
      </MemoryRouter>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Issue Token" }));
    const issueHeading = await screen.findByRole("heading", { name: "Issue Token" });
    const issuePanel = issueHeading.closest("section");
    expect(issuePanel).not.toBeNull();
    const form = within(issuePanel as HTMLElement);

    await form.findByRole("option", { name: "alice@example.com" });
    fireEvent.change(form.getByRole("combobox", { name: "Owner" }), { target: { value: "user-alice" } });
    fireEvent.change(form.getByRole("combobox", { name: "Project" }), { target: { value: "project-1" } });
    expect(form.getByRole("button", { name: "Issue Token" })).toBeEnabled();

    fireEvent.change(form.getByRole("textbox", { name: "Owner search" }), { target: { value: "bob" } });
    expect(form.getByRole("button", { name: "Issue Token" })).toBeDisabled();
    expect(form.getByRole("combobox", { name: "Owner" })).toBeDisabled();

    await form.findByRole("option", { name: "bob@example.com" });
    expect(form.queryByRole("option", { name: "alice@example.com" })).not.toBeInTheDocument();
    expect(form.getByRole("button", { name: "Issue Token" })).toBeDisabled();

    fireEvent.change(form.getByRole("combobox", { name: "Owner" }), { target: { value: "user-bob" } });
    fireEvent.click(form.getByRole("button", { name: "Issue Token" }));

    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]?.user_id).toBe("user-bob");
  });
});
