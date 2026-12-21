import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ThemeToggle } from "@/components/theme-toggle";

const { fetchMock } = vi.hoisted(() => ({ fetchMock: vi.fn().mockResolvedValue({}) }));
vi.mock("@/lib/api", () => ({ apiFetch: fetchMock }));

afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); document.documentElement.classList.remove("dark"); });
beforeEach(() => { fetchMock.mockClear(); });

function systemPreference() {
  const listeners = new Set<() => void>();
  const media = {
    matches: false,
    addEventListener: vi.fn((_name: string, listener: () => void) => listeners.add(listener)),
    removeEventListener: vi.fn((_name: string, listener: () => void) => listeners.delete(listener)),
  };
  vi.stubGlobal("matchMedia", vi.fn().mockReturnValue(media));
  return { media, listeners, change(dark: boolean) {
    media.matches = dark;
    act(() => { for (const listener of listeners) listener(); });
  } };
}

describe("Optional theme storage", () => {
  it("follows OS changes in System mode without a server mutation and stops after an explicit preference", () => {
    vi.spyOn(Storage.prototype, "getItem").mockReturnValue("system");
    const preference = systemPreference();
    const view = render(<ThemeToggle />);
    expect(preference.listeners.size).toBe(1);
    expect(document.documentElement).not.toHaveClass("dark");
    preference.change(true);
    expect(document.documentElement).toHaveClass("dark");
    expect(fetchMock).not.toHaveBeenCalled();
    fireEvent.change(screen.getByRole("combobox", { name: "Color theme" }), { target: { value: "light" } });
    expect(preference.listeners.size).toBe(0);
    preference.change(true);
    expect(document.documentElement).not.toHaveClass("dark");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    view.unmount();
  });

  it("retains an explicit saved theme, then subscribes on System and removes the subscription on unmount", () => {
    vi.spyOn(Storage.prototype, "getItem").mockReturnValue("dark");
    const preference = systemPreference();
    const view = render(<ThemeToggle />);
    expect(document.documentElement).toHaveClass("dark");
    expect(preference.listeners.size).toBe(0);
    preference.change(false);
    expect(document.documentElement).toHaveClass("dark");
    fireEvent.change(screen.getByRole("combobox", { name: "Color theme" }), { target: { value: "system" } });
    expect(document.documentElement).not.toHaveClass("dark");
    expect(preference.listeners.size).toBe(1);
    preference.change(true);
    expect(document.documentElement).toHaveClass("dark");
    view.unmount();
    expect(preference.listeners.size).toBe(0);
    preference.change(false);
    expect(document.documentElement).toHaveClass("dark");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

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
