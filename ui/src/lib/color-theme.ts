export const COLOR_THEMES = ["system", "light", "dark"] as const;
export type ColorTheme = (typeof COLOR_THEMES)[number];

let preference: ColorTheme = "system";
let subscribers = 0;
let stop: (() => void) | null = null;

function syncSubscription() {
  if (stop && (preference !== "system" || subscribers === 0)) {
    stop();
    stop = null;
  }
  if (!stop && preference === "system" && subscribers > 0) {
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    const update = () => document.documentElement.classList.toggle("dark", media.matches);
    media.addEventListener?.("change", update);
    stop = () => media.removeEventListener?.("change", update);
    update();
  }
}

export function savedColorTheme(): ColorTheme {
  try {
    const value = localStorage.getItem("share_sentinel_theme");
    return COLOR_THEMES.includes(value as ColorTheme) ? value as ColorTheme : "system";
  } catch { /* Keep the current preference when optional storage is blocked. */ }
  return preference;
}

export function applyColorTheme(theme: ColorTheme) {
  preference = theme;
  document.documentElement.classList.toggle(
    "dark", theme === "dark" || (theme === "system" && window.matchMedia("(prefers-color-scheme: dark)").matches),
  );
  syncSubscription();
}

/** App and standalone controls share one listener; the app survives navbar unmount. */
export function trackColorTheme() {
  subscribers += 1;
  syncSubscription();
  let active = true;
  return () => {
    if (!active) return;
    active = false;
    subscribers -= 1;
    syncSubscription();
  };
}
