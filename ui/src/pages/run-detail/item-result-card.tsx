import { ExposureBadge, ProviderBadge } from "@/components/provider-context";
import { metadataString, normalizedProvider, safeExternalUrl } from "@/lib/provider-context";
import { formatBytes } from "./presentation";
import type { Item } from "./types";

export function ItemResultCard({ item }: { item: Item }) {
  const provider = normalizedProvider(item.provider);
  const exposure = item.exposure || (provider === "sharepoint" ? "UNKNOWN" : null);
  const webUrl = safeExternalUrl(item.web_url);
  const driveId = metadataString(item.metadata, "drive_id", "driveId");
  const siteId = metadataString(item.metadata, "site_id", "siteId");
  const siteName = metadataString(
    item.endpoint_metadata,
    "display_name",
    "displayName",
    "site_name",
    "siteName",
    "name",
  );
  const sourceLabel = siteName || item.hostname || item.endpoint_key;

  return (
    <li
      className={`rounded-2xl border px-3 py-3 text-xs dark:border-slate-700 ${item.deleted ? "border-slate-300 bg-slate-100/80 text-muted dark:bg-slate-900/80" : "border-slate-300"}`}
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1 break-all font-mono">{item.path}</div>
        <div className="flex flex-wrap items-center gap-1">
          {provider !== "unknown" ? <ProviderBadge provider={provider} /> : null}
          {exposure ? (
            <ExposureBadge compact evidence={item.exposure_evidence} exposure={exposure} />
          ) : null}
          {item.deleted ? (
            <span className="rounded bg-slate-200 px-1.5 py-0.5 font-semibold text-slate-700 dark:bg-slate-700 dark:text-slate-200">
              Deleted
            </span>
          ) : null}
        </div>
      </div>
      <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-muted dark:text-slate-400">
        {sourceLabel ? (
          <span className="max-w-full truncate" title={sourceLabel}>
            {provider === "sharepoint" ? "Site" : "Source"}: {sourceLabel}
          </span>
        ) : null}
        {item.resource_name ? (
          <span className="max-w-full truncate" title={item.resource_name}>
            {provider === "sharepoint" ? "Library" : "Resource"}: {item.resource_name}
          </span>
        ) : null}
        <span>{item.is_dir ? "Folder" : "File"}</span>
        {!item.is_dir && item.size_bytes != null ? <span>{formatBytes(item.size_bytes)}</span> : null}
        {item.mime_type ? <span>{item.mime_type}</span> : null}
        {item.mtime ? <span>Modified {new Date(item.mtime).toLocaleString()}</span> : null}
        {item.resource_id != null ? (
          <span>
            Resource: <code>{item.resource_id}</code>
          </span>
        ) : null}
        {item.provider_item_id ? (
          <span className="max-w-full truncate" title={item.provider_item_id}>
            Provider ID: <code>{item.provider_item_id}</code>
          </span>
        ) : null}
        {driveId ? (
          <span className="max-w-full truncate" title={driveId}>
            Drive: <code>{driveId}</code>
          </span>
        ) : null}
        {siteId ? (
          <span className="max-w-full truncate" title={siteId}>
            Site: <code>{siteId}</code>
          </span>
        ) : null}
      </div>
      {webUrl ? (
        <a
          className="mt-2 inline-flex rounded text-xs font-semibold text-sky-700 underline underline-offset-2 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-sky-500 dark:text-sky-300"
          href={webUrl}
          rel="noreferrer"
          target="_blank"
        >
          {provider === "sharepoint" ? "Open in SharePoint" : "Open source item"}{" "}
          <span aria-hidden="true" className="ml-1">
            ↗
          </span>
        </a>
      ) : item.web_url ? (
        <p className="mt-2 text-xs font-semibold text-amber-700 dark:text-amber-300">
          Unsafe external URL blocked.
        </p>
      ) : null}
    </li>
  );
}
