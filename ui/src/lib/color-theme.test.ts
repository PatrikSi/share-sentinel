import { afterEach, describe, expect, it, vi } from "vitest";
import { applyColorTheme, savedColorTheme, trackColorTheme } from "@/lib/color-theme";

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  document.documentElement.classList.remove("dark");
});

describe("shared application color preference", () => {
  it("keeps one system listener through navbar unmount and releases it after the application stops", () => {
    const listeners = new Set<() => void>();
    const media = {
      matches: false,
      addEventListener: vi.fn((_name: string, handler: () => void) => listeners.add(handler)),
      removeEventListener: vi.fn((_name: string, handler: () => void) => listeners.delete(handler)),
    };
    vi.stubGlobal("matchMedia", vi.fn().mockReturnValue(media));
    applyColorTheme("system");
    const app = trackColorTheme(), navbar = trackColorTheme();
    expect(listeners.size).toBe(1);
    navbar();
    navbar(); // Cleanup is idempotent under repeated lifecycle cleanup.
    expect(listeners.size).toBe(1);
    media.matches = true;
    for (const listener of listeners) listener();
    expect(document.documentElement).toHaveClass("dark");
    app();
    expect(listeners.size).toBe(0);
  });

  it("keeps the in-memory explicit preference when optional storage is blocked", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new DOMException("Blocked"); });
    applyColorTheme("light");
    expect(savedColorTheme()).toBe("light");
    expect(document.documentElement).not.toHaveClass("dark");
  });

  it.each([null, "invalid"])("defaults readable missing or invalid stored preference %s to System", (value) => {
    vi.spyOn(Storage.prototype, "getItem").mockReturnValue(value);
    applyColorTheme("dark");
    expect(savedColorTheme()).toBe("system");
  });
});
