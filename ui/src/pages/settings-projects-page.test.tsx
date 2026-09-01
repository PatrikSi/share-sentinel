import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SettingsProjectsPage } from "@/pages/settings-projects-page";

const { apiFetchMock } = vi.hoisted(() => ({ apiFetchMock: vi.fn() }));

vi.mock("@/lib/api", () => ({ apiFetch: apiFetchMock }));

describe("SettingsProjectsPage query recovery", () => {
  beforeEach(() => {
    apiFetchMock.mockReset();
    apiFetchMock.mockImplementation(async (path: string) => {
      if (path.includes("q=broken")) throw new Error("catalog service timed out");
      return {
        items: [
          {
            id: "project-1",
            name: "Confirmed Project",
            created_at: "2026-08-31T00:00:00Z",
            member_count: 2,
            admin_count: 1,
            token_count: 1,
            active_token_count: 1,
            run_count: 3,
            artifact_count: 3,
            blocking_run_count: 0,
            has_blocking_runs: false,
            last_run_at: "2026-08-31T00:00:00Z",
          },
        ],
        next_cursor: null,
      };
    });
  });

  it("keeps last-confirmed rows visible and labels a failed filtered request", async () => {
    render(
      <MemoryRouter>
        <SettingsProjectsPage />
      </MemoryRouter>,
    );

    expect(await screen.findByText("Confirmed Project")).toBeInTheDocument();
    fireEvent.change(screen.getByRole("searchbox", { name: "Search" }), { target: { value: "broken" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply Search" }));

    expect(await screen.findByText(/catalog service timed out/)).toBeInTheDocument();
    expect(screen.getByText("Confirmed Project")).toBeInTheDocument();
    expect(screen.queryByText("No projects matched the current search.")).not.toBeInTheDocument();
  });
});
