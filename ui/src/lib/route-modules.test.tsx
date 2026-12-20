import { describe, expect, it, vi } from "vitest";
import { Suspense, useState } from "react";
import { fireEvent, render, screen } from "@testing-library/react";

import { lazyRoute, prefetchRoute, prepareRequestedRoute } from "@/lib/route-modules";

const { loaded } = vi.hoisted(() => ({ loaded: [] as string[] }));
vi.mock("@/lib/runtime-config", () => ({ CODE_PREFETCH: false }));
vi.mock("@/pages/settings-layout", () => { loaded.push("layout"); return { SettingsLayout: () => null }; });
vi.mock("@/pages/settings-overview-page", () => { loaded.push("overview"); return { SettingsOverviewPage: () => { const [draft, setDraft] = useState(0); return <button onClick={() => setDraft((value) => value + 1)}>Draft {draft}</button>; } }; });
vi.mock("@/pages/account-page", () => { loaded.push("account"); return { AccountPage: () => { const [draft, setDraft] = useState(0); return <button onClick={() => setDraft((value) => value + 1)}>Account draft {draft}</button>; } }; });

describe("public route code preparation", () => {
  it("keeps speculative prefetch disabled but prepares an explicitly requested layout and child together", async () => {
    prefetchRoute("/account", true);
    await prepareRequestedRoute("/");
    expect(loaded).toEqual([]);
    await prepareRequestedRoute("/settings/general");
    expect([...loaded].sort()).toEqual(["layout", "overview"]);
    await prepareRequestedRoute("/settings");
    expect(loaded).toHaveLength(2);
  });
  it("renders prepared code synchronously and preserves its draft across shell renders", async () => {
    await prepareRequestedRoute("/settings/general");
    const Route = lazyRoute("SettingsOverviewPage");
    const view = render(<Suspense fallback={<p>Loading route</p>}><Route /></Suspense>);
    fireEvent.click(screen.getByRole("button", { name: "Draft 0" }));
    view.rerender(<Suspense fallback={<p>Loading route</p>}><Route /></Suspense>);
    expect(screen.getByRole("button", { name: "Draft 1" })).toBeInTheDocument();
    expect(screen.queryByText("Loading route")).not.toBeInTheDocument();
  });
  it("preserves a draft after a genuinely suspended route has finished loading", async () => {
    const Route = lazyRoute("AccountPage");
    const view = render(<Suspense fallback={<p>Loading route</p>}><Route /></Suspense>);
    expect(screen.getByText("Loading route")).toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: "Account draft 0" }));
    view.rerender(<Suspense fallback={<p>Loading route</p>}><Route /></Suspense>);
    expect(screen.getByRole("button", { name: "Account draft 1" })).toBeInTheDocument();
  });
});
