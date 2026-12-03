import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ThemeToggle } from "@/components/theme-toggle";

const { fetchMock } = vi.hoisted(() => ({ fetchMock: vi.fn().mockResolvedValue({}) }));
vi.mock("@/lib/api", () => ({ apiFetch: fetchMock }));

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); document.documentElement.classList.remove("dark"); });

describe("Optional theme storage", () => {
  it("keeps theme controls working when browser storage is blocked", () => {
    vi.stubGlobal("matchMedia", vi.fn().mockReturnValue({ matches: false }));
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new DOMException("Storage blocked", "SecurityError"); });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => { throw new DOMException("Storage blocked", "SecurityError"); });
    render(<ThemeToggle />);
    const select = screen.getByRole("combobox", { name: "Color theme" });
    expect(select).toHaveValue("system");
    fireEvent.change(select, { target: { value: "dark" } });
    expect(select).toHaveValue("dark");
    expect(document.documentElement).toHaveClass("dark");
    expect(fetchMock).toHaveBeenCalled();
  });
});
