import { useEffect, useState } from "react";

type ColumnPreference<T extends string> = {
  storageKey: string;
  options: Array<{ key: T }>;
  fallback: T[];
  legacyStorageKey?: string;
  migrationDefaults?: T[];
};

function readStoredColumns<T extends string>(
  { storageKey, options, fallback, legacyStorageKey, migrationDefaults = [] }: ColumnPreference<T>,
): T[] {
  if (typeof window === "undefined") return fallback;
  try {
    const stored = localStorage.getItem(storageKey);
    const legacyStored = stored === null && legacyStorageKey ? localStorage.getItem(legacyStorageKey) : null;
    const parsed = JSON.parse(stored ?? legacyStored ?? "[]");
    if (!Array.isArray(parsed)) return fallback;
    const allowed = new Set(options.map((option) => option.key));
    const selected = parsed.filter((value): value is T => typeof value === "string" && allowed.has(value as T));
    if (selected.length === 0) return fallback;
    const migrated = legacyStored === null ? selected : [...selected, ...migrationDefaults];
    return [...new Set(migrated)];
  } catch {
    return fallback;
  }
}

function persistInventoryPreference(storageKey: string, value: string): string | null {
  try {
    localStorage.setItem(storageKey, value);
    return null;
  } catch (error) {
    const reason = error instanceof Error ? error.message : "Browser storage is unavailable.";
    return `${reason} This display preference will last only until the page is closed.`;
  }
}

// Display-only browser preferences; never store query results or credentials.
export function useColumnPreference<T extends string>(config: ColumnPreference<T>) {
  const [columns, setColumns] = useState<T[]>(() => readStoredColumns(config));
  const [warning, setWarning] = useState<string | null>(null);
  useEffect(() => {
    const error = persistInventoryPreference(config.storageKey, JSON.stringify(columns));
    if (error) setWarning(error);
  }, [columns, config.storageKey]);
  function toggle(column: T) {
    setColumns((current) => current.includes(column)
      ? current.length === 1 ? current : current.filter((entry) => entry !== column)
      : [...current, column]);
  }
  function move(column: T, direction: -1 | 1) {
    setColumns((current) => {
      const from = current.indexOf(column);
      const to = from + direction;
      if (from < 0 || to < 0 || to >= current.length) return current;
      const next = [...current];
      [next[from], next[to]] = [next[to], next[from]];
      return next;
    });
  }
  return { columns, setColumns, toggle, move, warning };
}

export function useInventoryDensity() {
  const [density, setDensity] = useState<"compact" | "comfortable">(() => {
    try { return localStorage.getItem("share_sentinel_inventory_density") === "comfortable" ? "comfortable" : "compact"; }
    catch { return "compact"; }
  });
  const [warning, setWarning] = useState<string | null>(null);
  useEffect(() => {
    const error = persistInventoryPreference("share_sentinel_inventory_density", density);
    if (error) setWarning(error);
  }, [density]);
  return { density, setDensity, warning };
}
