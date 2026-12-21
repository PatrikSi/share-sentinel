import type { SavedQuery } from "./types";

export const MAX_SAVED_QUERIES = 25;

let localSequence = 0;
/** Local preference keys also work on development origins without randomUUID. */
export function newSavedQueryId(existing: SavedQuery[]): string {
  if (typeof globalThis.crypto?.randomUUID === "function") return globalThis.crypto.randomUUID();
  let id: string;
  do {
    id = `local-${Date.now().toString(36)}-${(++localSequence).toString(36)}`;
  } while (existing.some((query) => query.id === id));
  return id;
}

export function parseSavedQueries(raw: string | null): SavedQuery[] {
  if (!raw) return [];
  const parsed: unknown = JSON.parse(raw);
  if (!Array.isArray(parsed)) throw new Error("Saved search data is not a list.");

  return parsed
    .filter((entry): entry is Record<string, unknown> => !!entry && typeof entry === "object")
    .filter(
      (entry) =>
        typeof entry.id === "string" &&
        typeof entry.label === "string" &&
        entry.label.trim().length > 0 &&
        typeof entry.q === "string" &&
        typeof entry.ext === "string",
    )
    .slice(-MAX_SAVED_QUERIES)
    .map((entry) => ({
      id: entry.id as string,
      label: (entry.label as string).trim(),
      q: entry.q as string,
      ext: entry.ext as string,
      provider: typeof entry.provider === "string" ? entry.provider : "",
      exposure: typeof entry.exposure === "string" ? entry.exposure : "",
      includeDeleted: entry.includeDeleted === true,
    }));
}
