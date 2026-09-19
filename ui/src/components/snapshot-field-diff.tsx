import { useState } from "react";

export const RESOURCE_DIFF_FIELDS = [
  ["name", "Resource name"], ["endpoint_key", "Endpoint / site"], ["hostname", "Hostname"],
  ["provider_resource_id", "Provider resource ID"], ["resource_type", "Resource type"],
  ["access_level", "Recorded access level"], ["access_capabilities", "Observed capabilities"],
  ["exposure", "Recorded exposure"], ["lifecycle_state", "Lifecycle"],
  ["item_count", "Item count"], ["file_count", "File count"], ["folder_count", "Folder count"],
  ["total_size_bytes", "Observed bytes"], ["access_evidence_summary", "Access evidence summary"],
] as const;

export const ITEM_DIFF_FIELDS = [
  ["path", "Path"], ["name", "Name"], ["is_dir", "Directory"], ["provider_item_id", "Provider item ID"],
  ["provider_parent_id", "Provider parent ID"], ["size_bytes", "Size (bytes)"], ["allocation_size_bytes", "Allocation (bytes)"],
  ["mtime", "Modified time"], ["created_at", "Created time"], ["accessed_at", "Accessed time"], ["changed_at", "Metadata change time"],
  ["file_attributes", "File attributes"], ["mime_type", "Content type"], ["web_url", "Recorded URL"],
  ["exposure", "Recorded exposure"], ["permission_comparable", "Permission evidence comparable"],
  ["provider_metadata_hash", "Provider metadata fingerprint"], ["permission_evidence_hash", "Permission evidence fingerprint"],
  ["permission_quality_hash", "Permission coverage fingerprint"],
] as const;

function canonical(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).sort(([left], [right]) => left.localeCompare(right)).map(([key, entry]) => [key, canonical(entry)]));
  return value ?? null;
}

function renderValue(value: unknown): string {
  if (value === null || value === undefined) return "Not recorded";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "number") return value.toLocaleString();
  if (typeof value === "string") return value || "Empty recorded value";
  return JSON.stringify(canonical(value), null, 2);
}

export function SnapshotFieldDiff({ before, after, fields, title = "Recorded field differences" }: {
  before: object | null | undefined;
  after: object | null | undefined;
  fields: ReadonlyArray<readonly [string, string]>;
  title?: string;
}) {
  const [showAll, setShowAll] = useState(false);
  const left = before as Record<string, unknown> | null | undefined;
  const right = after as Record<string, unknown> | null | undefined;
  const rows = fields.filter(([key]) => (left && key in left) || (right && key in right)).map(([key, label]) => ({
    key, label,
    changed: !left || !right || JSON.stringify(canonical(left[key])) !== JSON.stringify(canonical(right[key])),
    before: left ? renderValue(left[key]) : "No baseline snapshot",
    after: right ? renderValue(right[key]) : "No current snapshot",
  }));
  const visible = showAll ? rows : rows.filter((row) => row.changed);
  return <section className="space-y-3" aria-label={title}>
    <div className="flex flex-wrap items-center justify-between gap-2"><h3 className="font-semibold">{title}</h3><label className="text-sm"><input checked={showAll} onChange={(event) => setShowAll(event.target.checked)} type="checkbox" /> Show unchanged recorded fields</label></div>
    <p className="text-sm">Values describe retained snapshots. A missing value or snapshot is unavailable evidence; the comparison’s interpretation determines whether absence is conclusive.</p>
    {visible.length > 0 ? <div className="comparison-table-scroll"><table className="comparison-table snapshot-diff-table"><caption className="sr-only">{title}</caption><thead><tr><th>Field</th><th>Baseline</th><th>Current</th></tr></thead><tbody>{visible.map((row) => <tr key={row.key}><th scope="row">{row.label}{row.changed ? <small>Recorded difference</small> : null}</th><td><pre className="whitespace-pre-wrap break-all text-xs">{row.before}</pre></td><td><pre className="whitespace-pre-wrap break-all text-xs">{row.after}</pre></td></tr>)}</tbody></table></div> : <p className="text-sm">No differences in these retained fields. Other evidence may determine the published change classification.</p>}
    {rows.some((row) => row.changed && row.key.endsWith("_hash")) ? <p className="text-sm">Fingerprints identify changes in recorded evidence. Permission entries and effective rights cannot be reconstructed from these fingerprints; inspect the retained run evidence for available details.</p> : null}
  </section>;
}
