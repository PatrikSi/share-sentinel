import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ProjectNav } from "@/components/project-nav";
vi.mock("@/lib/dashboard-workspace", () => ({
  useDashboardWorkspace: () => ({
    inProjectArea: true,
    selectedProject: "project-a",
    selectedProjectName: "Project A",
  }),
}));
vi.mock("@/lib/auth", () => ({ useSession: () => ({ status: "authenticated" }) }));
vi.mock("@/lib/route-modules", () => ({ prefetchRoute: vi.fn() }));
function rect(left: number, right: number) {
  return {
    left,
    right,
    top: 56,
    bottom: 96,
    width: right - left,
    height: 40,
    x: left,
    y: 56,
    toJSON: () => ({}),
  } as DOMRect;
}
describe("active project navigation visibility", () => {
  afterEach(() => vi.restoreAllMocks());
  it.each([
    ["notifications", "Notifications"],
    ["policies", "Policy settings"],
  ])("reveals the %s tab horizontally without scrolling the document", (section, label) => {
    const scrollDocument = vi.spyOn(window, "scrollTo");
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (
      this: HTMLElement,
    ) {
      return this.classList.contains("project-nav")
        ? rect(0, 390)
        : this.getAttribute("aria-current") === "page"
          ? rect(530, 650)
          : rect(0, 100);
    });
    render(
      <MemoryRouter initialEntries={[`/projects/project-a/${section}`]}>
        <ProjectNav />
      </MemoryRouter>,
    );
    expect(screen.getByRole("link", { name: label })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("navigation").scrollLeft).toBe(268);
    expect(scrollDocument).not.toHaveBeenCalled();
  });
});
