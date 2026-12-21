import { useEffect, useState } from "react";

import { apiFetch } from "@/lib/api";
import { COLOR_THEMES, applyColorTheme, savedColorTheme, trackColorTheme, type ColorTheme } from "@/lib/color-theme";

export function ThemeToggle() {
  const [theme, setTheme] = useState<ColorTheme>("system");

  useEffect(() => {
    const saved = savedColorTheme();
    setTheme(saved);
    applyColorTheme(saved);
    return trackColorTheme();
  }, []);

  async function updateTheme(next: ColorTheme) {
    setTheme(next);
    try { localStorage.setItem("share_sentinel_theme", next); } catch { /* Keep the in-memory preference. */ }
    applyColorTheme(next);
    try {
      await apiFetch("/auth/me/theme", {
        method: "PATCH",
        body: JSON.stringify({ ui_theme: next }),
      });
    } catch {
      // Keep local preference even when backend update fails.
    }
  }

  return (
    <label className="app-theme-select">
      <span className="sr-only">Color theme</span>
      <span aria-hidden="true">◐</span>
      <select aria-label="Color theme" onChange={(event) => updateTheme(event.target.value as ColorTheme)} value={theme}>
        {COLOR_THEMES.map((entry) => <option key={entry} value={entry}>{entry[0].toUpperCase() + entry.slice(1)}</option>)}
      </select>
    </label>
  );
}
