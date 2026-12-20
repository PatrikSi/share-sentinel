import { closeSync, lstatSync, fsyncSync, openSync, readFileSync, renameSync, writeSync } from "node:fs";
import { createHash } from "node:crypto";

export const LIMITS = Object.freeze({
  rows: 5000,
  bytes: 20 * 1024 * 1024,
  row_bytes: 8192,
  manifest_bytes: 256 * 1024,
  retention_days: 7,
});
export const ROUTES = Object.freeze([
  "login",
  "dashboard",
  "inventory",
  "run",
  "findings",
  "comparison",
]);
const NUMBERS = new Set([
  "sample",
  "visible_ready_ms",
  "settled_ready_ms",
  "lcp_ms",
  "fcp_ms",
  "dom_content_loaded_ms",
  "document_transfer_bytes",
  "asset_timing_count",
  "asset_transfer_bytes",
  "asset_encoded_bytes",
  "asset_decoded_bytes",
  "api_timing_count",
  "api_transfer_bytes",
  "api_duration_max_ms",
  "longtask_count",
  "longtask_total_ms",
  "longtask_max_ms",
  "event_entries",
  "event_duration_max_ms",
  "event_input_delay_max_ms",
  "event_processing_max_ms",
  "event_interaction_count",
  "action_longtask_count",
  "action_longtask_total_ms",
  "action_settled_ms",
  "observer_omitted",
  "api_requests",
  "asset_requests",
  "other_requests",
  "http_errors",
  "page_errors",
  "action_api_requests",
]);
const ENUMS = {
  kind: ["navigation", "interaction", "failure"],
  engine: ["chromium", "firefox", "webkit"],
  route: ROUTES,
  mode: ["cold-context", "warm-navigation"],
  visibility: ["visible", "hidden"],
  event_status: ["unsupported", "observed", "no-entry-at-16ms"],
  failure_code: [
    "route-or-interaction-contract",
    "unexpected-http-status",
    "page-javascript-error",
    "observer-overflow",
    "outside-origin-request",
  ],
};
export const sha256 = (value) => createHash("sha256").update(value).digest("hex");

export function sanitize(row, variants) {
  const safe = {};
  for (const [key, choices] of Object.entries({ ...ENUMS, variant: variants })) {
    if (row[key] === undefined) continue;
    if (!choices.includes(row[key])) throw Error("Unsupported profile enum");
    safe[key] = row[key];
  }
  for (const key of ["kind", "engine", "route", "mode", "variant"])
    if (safe[key] === undefined) throw Error("Incomplete profile identity");
  for (const key of NUMBERS) {
    if (row[key] === undefined) continue;
    const value = row[key];
    if (value !== null && (typeof value !== "number" || !Number.isFinite(value) || value < 0))
      throw Error("Profile metrics must be finite nonnegative numbers or null");
    safe[key] = value === null ? null : Math.round(value * 1000) / 1000;
  }
  if (row.support) {
    safe.support = {};
    for (const key of ["lcp", "event", "longtask", "secure_context"]) {
      if (typeof row.support[key] !== "boolean") throw Error("Invalid API support marker");
      safe.support[key] = row.support[key];
    }
  }
  return safe;
}

export function statistics(rows, metric) {
  const present = rows
    .map((row) => row[metric])
    .filter((value) => value !== null && value !== undefined)
    .sort((a, b) => a - b);
  const n = present.length;
  return {
    n,
    missing_or_censored: rows.length - n,
    min: n ? present[0] : null,
    median: n ? (present[Math.floor((n - 1) / 2)] + present[Math.ceil((n - 1) / 2)]) / 2 : null,
    p95: n ? present[Math.ceil(0.95 * n) - 1] : null,
    max: n ? present[n - 1] : null,
  };
}

export function summarize(rows) {
  const groups = new Map();
  for (const row of rows) {
    if (row.kind === "failure") continue;
    const key = JSON.stringify([row.engine, row.variant, row.route, row.mode]);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(row);
  }
  return Array.from(groups.entries())
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([key, entries]) => {
      const [engine, variant, route, mode] = JSON.parse(key);
      const nav = entries.filter((row) => row.kind === "navigation"),
        action = entries.filter((row) => row.kind === "interaction");
      return {
        engine,
        variant,
        route,
        mode,
        n_documents: nav.length,
        n_interactions: action.length,
        navigation: Object.fromEntries(
          [
            "visible_ready_ms",
            "settled_ready_ms",
            "lcp_ms",
            "asset_transfer_bytes",
            "asset_encoded_bytes",
            "asset_decoded_bytes",
            "api_requests",
            "longtask_count",
            "longtask_total_ms",
            "longtask_max_ms",
          ].map((metric) => [metric, statistics(nav, metric)]),
        ),
        interaction: Object.fromEntries(
          [
            "action_settled_ms",
            "event_duration_max_ms",
            "event_input_delay_max_ms",
            "action_longtask_count",
            "action_longtask_total_ms",
            "action_api_requests",
          ].map((metric) => [metric, statistics(action, metric)]),
        ),
        event_status_counts: Object.fromEntries(
          ["unsupported", "observed", "no-entry-at-16ms"].map((status) => [
            status,
            action.filter((row) => row.event_status === status).length,
          ]),
        ),
      };
    });
}

export class Profile {
  constructor(path, metadata, variants, limits = LIMITS) {
    this.path = path;
    this.metadata = metadata;
    this.variants = variants;
    this.limits = limits;
    this.rows = [];
    this.bytes = 0;
    this.omitted = 0;
    this.failed = 0;
    this.closed = false;
    this.created = new Date();
    if (lstatSync(path + "/manifest.json", { throwIfNoEntry: false }))
      throw Error("Refusing an existing profile");
    this.stream = openSync(path + "/samples.ndjson", "wx", 0o600);
    try {
      this.manifest("in_progress");
    } catch (error) {
      closeSync(this.stream);
      throw error;
    }
  }
  write(row) {
    const safe = sanitize(row, this.variants),
      encoded = JSON.stringify(safe) + "\n";
    if (
      this.rows.length >= this.limits.rows ||
      Buffer.byteLength(encoded) > this.limits.row_bytes ||
      this.bytes + Buffer.byteLength(encoded) > this.limits.bytes - this.limits.manifest_bytes
    ) {
      this.omitted++;
      return false;
    }
    writeSync(this.stream, encoded);
    this.rows.push(safe);
    this.bytes += Buffer.byteLength(encoded);
    return true;
  }
  manifest(status, final = false) {
    const metadata = {
      ...this.metadata,
      ...(final
        ? {
            summary: summarize(this.rows),
            sample_sha256: sha256(readFileSync(this.path + "/samples.ndjson")),
          }
        : {}),
    };
    const value = {
      schema_version: 1,
      kind: "share-sentinel-private-profile",
      status,
      created_at: this.created.toISOString(),
      expires_at: new Date(this.created.getTime() + this.limits.retention_days * 86400000).toISOString(),
      limits: this.limits,
      samples: { rows: this.rows.length, bytes: this.bytes, omitted: this.omitted, failed: this.failed },
      metadata,
    };
    // Compact JSON keeps the full bounded summary inside the reserved manifest budget.
    const encoded = JSON.stringify(value) + "\n";
    if (
      Buffer.byteLength(encoded) > this.limits.manifest_bytes ||
      this.bytes + Buffer.byteLength(encoded) > this.limits.bytes
    )
      throw Error("Profile manifest exceeds byte budget");
    const pending = this.path + "/manifest.pending",
      descriptor = openSync(pending, "wx", 0o600);
    try {
      writeSync(descriptor, encoded);
      fsyncSync(descriptor);
    } finally {
      closeSync(descriptor);
    }
    renameSync(pending, this.path + "/manifest.json");
  }
  finish(interrupted = false) {
    if (this.closed) return;
    fsyncSync(this.stream);
    closeSync(this.stream);
    this.closed = true;
    this.manifest(
      interrupted ? "interrupted" : this.failed || this.omitted ? "partial" : "complete",
      true,
    );
  }
}
