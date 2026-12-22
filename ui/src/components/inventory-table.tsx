import type { ReactNode } from "react";
import { AccessCapabilityCell } from "@/components/access-capability-cell";
import { AccessEvidenceSummaryCell } from "@/components/access-evidence-summary";
import { ExposureBadge, ProviderBadge } from "@/components/provider-context";
import { SharePointAssessmentCell } from "@/components/sharepoint-assessment-cell";
import { deriveSharePointAssessment, formatAssessmentBytes } from "@/lib/inventory-assessment";
import { endpointConnectionTarget, itemConnectionTarget, resourceConnectionTarget, type InventoryConnectionTarget } from "@/lib/inventory-connection";
import type { InventoryQueryField } from "@/lib/inventory-query";
import { assessedIdentity, collectionLimitationLabel, collectionModeLabel, exposureLabel, metadataString, normalizedProvider, providerLabel, resourceTypeLabel, safeExternalUrl } from "@/lib/provider-context";
import { ITEM_COLUMN_OPTIONS, RESOURCE_COLUMN_OPTIONS, ENDPOINT_COLUMN_OPTIONS, type CellFilterField, type EndpointColumnKey, type InventoryEndpoint, type InventoryItem, type InventoryResource, type ItemColumnKey, type ResourceColumnKey, type RunOption, type SelectedAccessEvidence, type SelectedSharePointAssessment } from "@/lib/inventory-view";

function formatBytes(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(value < 10 * 1024 ? 1 : 0)} KB`;
  if (value < 1024 * 1024 * 1024) return `${(value / (1024 * 1024)).toFixed(value < 10 * 1024 * 1024 ? 1 : 0)} MB`;
  return `${(value / (1024 * 1024 * 1024)).toFixed(1)} GB`;
}

function formatTimestamp(value: string | null | undefined): string {
  if (!value) return "—";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString();
}

function formatFileAttributes(value: string[] | null | undefined): string {
  if (!value || value.length === 0) return "—";
  return value
    .map((attribute) => attribute.replaceAll("_", " ").replace(/\b\w/g, (character) => character.toUpperCase()))
    .join(", ");
}

type InventoryCellProps = {
  text: string;
  label: string;
  content?: ReactNode;
  filterField?: CellFilterField;
  filterScopeLabel?: string;
  filterValue?: string;
  mono?: boolean;
  badge?: "neutral" | "positive" | "warning" | "negative";
  onFilter: (field: InventoryQueryField, value: string, negated: boolean) => void;
  onCopy: (value: string, label: string) => void;
};

function InventoryCell({ text, label, content, filterField = null, filterScopeLabel, filterValue, mono = false, badge, onFilter, onCopy }: InventoryCellProps) {
  const exactValue = filterValue ?? text;
  const actionable = exactValue !== "" && exactValue !== "—";
  const filterTarget = filterScopeLabel || label;
  return (
    <div className="inventory-cell">
      {content || (
        <span
          className={`inventory-cell-text ${mono ? "is-mono" : ""} ${badge ? `inventory-value-badge is-${badge}` : ""}`}
          title={text === "—" ? undefined : text}
        >
          {text}
        </span>
      )}
      {actionable ? (
        <>
          <span className="inventory-cell-actions">
            {filterField ? (
              <>
                <button
                  aria-label={`Filter all results where ${filterTarget} exactly matches ${exactValue}`}
                  onClick={() => onFilter(filterField, exactValue, false)}
                  title={`Filter all results: ${filterTarget} exact match`}
                  type="button"
                >
                  =
                </button>
                <button
                  aria-label={`Exclude all results where ${filterTarget} exactly matches ${exactValue}`}
                  onClick={() => onFilter(filterField, exactValue, true)}
                  title={`Exclude all results: ${filterTarget} exact match`}
                  type="button"
                >
                  ≠
                </button>
              </>
            ) : null}
            <button aria-label={`Copy ${label}`} onClick={() => onCopy(exactValue, label)} title="Copy exact value" type="button">
              Copy
            </button>
          </span>
          <select
            aria-label={`Actions for ${label}`}
            className="inventory-cell-menu"
            defaultValue=""
            onChange={(event) => {
              const action = event.currentTarget.value;
              event.currentTarget.value = "";
              if (action === "filter" && filterField) onFilter(filterField, exactValue, false);
              if (action === "exclude" && filterField) onFilter(filterField, exactValue, true);
              if (action === "copy") onCopy(exactValue, label);
            }}
            title={`Actions for ${label}`}
          >
            <option disabled value="">•••</option>
            {filterField ? <option value="filter">Filter this value</option> : null}
            {filterField ? <option value="exclude">Exclude this value</option> : null}
            <option value="copy">Copy exact value</option>
          </select>
        </>
      ) : null}
    </div>
  );
}

function ConnectionCell({
  label,
  target,
  onCopy,
}: {
  label: string;
  target: InventoryConnectionTarget | null;
  onCopy: (value: string, label: string) => void;
}) {
  const connection = target?.kind === "url" ? safeExternalUrl(target.value) : target?.value || null;
  if (!connection) {
    return <span className="inventory-connection-unavailable">Unavailable</span>;
  }
  const isUrl = target?.kind === "url";
  return (
    <div className="inventory-connection-cell">
      {isUrl ? (
        <a
          aria-label={`Open SharePoint URL for ${label}`}
          className="inventory-external-link"
          href={connection}
          rel="noreferrer"
          target="_blank"
          title={connection}
        >
          Open <span aria-hidden="true">↗</span>
        </a>
      ) : (
        <code title={connection}>{connection}</code>
      )}
      <button
        aria-label={`Copy ${isUrl ? "URL" : "connection path"} for ${label}`}
        onClick={() => onCopy(connection, isUrl ? "SharePoint URL" : "Connection path")}
        title={`Copy ${isUrl ? "URL" : "connection path"}`}
        type="button"
      >
        Copy
      </button>
    </div>
  );
}

type TableContext = {
  runs: RunOption[];
  selectedAccessEvidence: SelectedAccessEvidence | null;
  onFilter: (field: InventoryQueryField, value: string, negated: boolean) => void;
  onCopy: (value: string, label: string) => void;
  onAssessment: (selection: SelectedSharePointAssessment) => void;
  onResourceItems: (resource: InventoryResource) => void;
  onAccessEvidence: (selection: SelectedAccessEvidence) => void;
};
export type InventoryTableProps = TableContext & (
  | { tab: "items"; rows: InventoryItem[]; columns: ItemColumnKey[]; onToggleColumn: (column: ItemColumnKey) => void }
  | { tab: "resources"; rows: InventoryResource[]; columns: ResourceColumnKey[]; onToggleColumn: (column: ResourceColumnKey) => void }
  | { tab: "endpoints"; rows: InventoryEndpoint[]; columns: EndpointColumnKey[]; onToggleColumn: (column: EndpointColumnKey) => void }
);

/** Typed presentation only: requests, authorization and scroll ownership stay outside. */
export function InventoryTable(props: InventoryTableProps) {
  const { runs, selectedAccessEvidence, onFilter: applyCellFilter, onCopy: copyExactValue,
    onAssessment: setSelectedSharePointAssessment, onResourceItems: viewCollectedResourceItems,
    onAccessEvidence: setSelectedAccessEvidence } = props;
  const contexts = new Map(runs.map((run) => [run.id, run.collection_context]));

  function assessmentScopeCell(runId: string, label: string): ReactNode {
    const context = contexts.get(runId);
    if (!context || Object.keys(context).length === 0) {
      return <InventoryCell text="Context not recorded" label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    }
    const mode = collectionModeLabel(context.collection_mode);
    const identity = assessedIdentity(context);
    const limitation = collectionLimitationLabel(context);
    const text = `${mode}${identity ? ` · ${identity}` : ""}${limitation ? ` · ${limitation}` : ""}`;
    return (
      <InventoryCell
        content={(
          <span className="inventory-assessment-scope" title={text}>
            <strong>{mode}</strong>
            {identity ? <small>{identity}</small> : null}
            {limitation ? <small className="is-partial">{limitation}</small> : null}
          </span>
        )}
        label={label}
        onCopy={copyExactValue}
        onFilter={applyCellFilter}
        text={text}
      />
    );
  }

  function itemContext(row: InventoryItem) {
    const provider = normalizedProvider(row.provider, row.share_type, row.resource_type);
    const resourceType = row.resource_type || (provider === "sharepoint" ? "sharepoint_library" : `${provider}_share`);
    const exposure = row.exposure || (provider === "sharepoint" ? "UNKNOWN" : null);
    const siteId = metadataString(row.metadata, "site_id", "siteId");
    const siteName = metadataString(row.endpoint_metadata, "display_name", "displayName", "site_name", "siteName", "name");
    const driveId = metadataString(row.metadata, "drive_id", "driveId");
    const fileArchiveStatus = metadataString(row.metadata, "file_archive_status", "fileArchiveStatus");
    const webUrl = safeExternalUrl(row.web_url);
    return { provider, resourceType, exposure, siteId, siteName, driveId, fileArchiveStatus, webUrl };
  }

  function itemCell(row: InventoryItem, column: ItemColumnKey, context: ReturnType<typeof itemContext>): ReactNode {
    const label = ITEM_COLUMN_OPTIONS.find((entry) => entry.key === column)?.label || column;
    const { provider, resourceType, exposure, siteId, siteName, driveId, fileArchiveStatus, webUrl } = context;
    if (column === "connection") {
      return (
        <ConnectionCell
          label={row.name}
          onCopy={copyExactValue}
          target={itemConnectionTarget({
            endpointKey: row.endpoint_key,
            hostname: row.hostname,
            ip: row.ip,
            provider,
            resourceType,
            shareType: row.share_type,
            resourceName: row.resource_name,
            path: row.path,
            isDirectory: row.is_dir,
            webUrl: row.web_url,
          })}
        />
      );
    }
    if (column === "path") return <InventoryCell text={row.path} label={label} filterField="path" mono onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "name") {
      return (
        <InventoryCell
          content={(
            <span className="flex min-w-0 items-center gap-1.5">
              <span className="inventory-cell-text" title={row.name}>{row.name}</span>
              {row.deleted ? <span className="rounded bg-slate-200 px-1.5 py-0.5 text-[10px] font-semibold text-slate-700 dark:bg-slate-700 dark:text-slate-200">Deleted</span> : null}
            </span>
          )}
          filterField="search"
          filterScopeLabel="any searchable item field"
          label={label}
          onCopy={copyExactValue}
          onFilter={applyCellFilter}
          text={row.name}
        />
      );
    }
    if (column === "resource_name") {
      return (
        <InventoryCell
          content={provider === "sharepoint" && siteName ? (
            <span className="inventory-assessment-scope" title={`${row.resource_name} · ${siteName}`}>
              <strong>{row.resource_name}</strong>
              <small>Site: {siteName}</small>
            </span>
          ) : undefined}
          filterField="share"
          label={label}
          onCopy={copyExactValue}
          onFilter={applyCellFilter}
          text={row.resource_name}
        />
      );
    }
    if (column === "provider") return <InventoryCell content={<ProviderBadge provider={provider} />} text={providerLabel(provider)} filterField="provider" filterValue={provider} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "assessment_scope") return assessmentScopeCell(row.run_id, label);
    if (column === "resource_type") return <InventoryCell text={resourceTypeLabel(resourceType)} filterField="resource_type" filterValue={resourceType} label={label} badge="neutral" onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "exposure") return exposure ? <InventoryCell content={<ExposureBadge evidence={row.exposure_evidence} exposure={exposure} />} text={exposureLabel(exposure)} filterField="exposure" filterValue={exposure} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} /> : <InventoryCell text="—" label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "share_type") return <InventoryCell text={row.share_type.toUpperCase()} label={label} badge="neutral" onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "access_level") {
      return (
        <AccessCapabilityCell
          accessLevel={row.access_level}
          capabilities={row.access_capabilities}
          evidenceScope={provider === "sharepoint" ? "Library scope" : provider === "smb" ? "Bounded share sample" : undefined}
          label={label}
          onCopy={copyExactValue}
          onFilter={(value, negated) => applyCellFilter("access", value, negated)}
        />
      );
    }
    if (column === "endpoint_key") return <InventoryCell text={row.endpoint_key} label={label} filterField="endpoint" filterScopeLabel="endpoint key, hostname, or IP" mono onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "hostname") return <InventoryCell text={siteName || row.hostname || "—"} label={label} filterField="endpoint" filterScopeLabel="site or host" onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "ip") return <InventoryCell text={row.ip || "—"} label={label} filterField="endpoint" filterScopeLabel="endpoint key, hostname, or IP" mono onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "run_name") return <InventoryCell text={row.run_name} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "run_id") return <InventoryCell text={row.run_id} label={label} mono onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "size_bytes") return <InventoryCell text={formatBytes(row.size_bytes)} filterValue={row.size_bytes == null ? "" : String(row.size_bytes)} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "allocation_size_bytes") return <InventoryCell text={formatBytes(row.allocation_size_bytes)} filterValue={row.allocation_size_bytes == null ? "" : String(row.allocation_size_bytes)} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "mtime") return <InventoryCell text={formatTimestamp(row.mtime)} filterValue={row.mtime || ""} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "created_at") return <InventoryCell text={formatTimestamp(row.created_at)} filterValue={row.created_at || ""} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "accessed_at") return <InventoryCell text={formatTimestamp(row.accessed_at)} filterValue={row.accessed_at || ""} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "changed_at") return <InventoryCell text={formatTimestamp(row.changed_at)} filterValue={row.changed_at || ""} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "file_attributes") return <InventoryCell text={formatFileAttributes(row.file_attributes)} filterValue={row.file_attributes?.join(",") || ""} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "web_url") return webUrl ? <InventoryCell content={<a className="inventory-external-link" href={webUrl} rel="noreferrer" target="_blank">Open item <span aria-hidden="true">↗</span></a>} text={webUrl} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} /> : <InventoryCell text={row.web_url ? "Unsafe URL blocked" : "—"} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "mime_type") return <InventoryCell text={row.mime_type || "—"} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "provider_item_id") return <InventoryCell text={row.provider_item_id || "—"} label={label} mono onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "provider_parent_id") return <InventoryCell text={row.provider_parent_id || "—"} label={label} mono onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "site_id") return <InventoryCell text={siteId || "—"} label={label} mono onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "drive_id") return <InventoryCell text={driveId || "—"} label={label} mono onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "file_archive_status") {
      if (provider !== "sharepoint" || row.is_dir) {
        return <InventoryCell text="Not applicable" filterValue="" label={label} badge="neutral" onFilter={applyCellFilter} onCopy={copyExactValue} />;
      }
      const normalized = fileArchiveStatus?.toLowerCase().replaceAll("-", "_") || "unknown";
      const presentation = normalized === "fully_archived"
        ? { text: "Fully archived", badge: "warning" as const }
        : normalized === "reactivating"
          ? { text: "Reactivating", badge: "warning" as const }
          : normalized === "not_archived"
            ? { text: "Not archived", badge: "positive" as const }
            : { text: "Unknown", badge: "neutral" as const };
      return <InventoryCell text={presentation.text} filterField="file_archive_status" filterValue={fileArchiveStatus || ""} label={label} badge={presentation.badge} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    }
    if (column === "deleted") return <InventoryCell text={row.deleted ? "Deleted" : "Current"} label={label} badge={row.deleted ? "warning" : "positive"} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    return <InventoryCell text={row.is_dir ? "Directory" : "File"} label={label} badge="neutral" filterField="item_type" filterValue={row.is_dir ? "directory" : "file"} onFilter={applyCellFilter} onCopy={copyExactValue} />;
  }

  function resourceContext(row: InventoryResource) {
    const provider = normalizedProvider(row.provider, row.share_type, row.resource_type);
    const resourceType = row.resource_type || (provider === "sharepoint" ? "sharepoint_library" : `${provider}_share`);
    const exposure = row.exposure || (provider === "sharepoint" ? "UNKNOWN" : null);
    const siteId = metadataString(row.metadata, "site_id", "siteId");
    const siteName = metadataString(row.endpoint_metadata, "display_name", "displayName", "site_name", "siteName", "name");
    const webUrl = safeExternalUrl(row.web_url);
    const collectionContext = contexts.get(row.run_id);
    const sharePointAssessment = provider === "sharepoint"
      ? deriveSharePointAssessment({
          scope: "resource",
          metadata: row.metadata,
          endpointMetadata: row.endpoint_metadata,
          itemCount: row.item_count,
          collectionContext,
        })
      : null;
    return { provider, resourceType, exposure, siteId, siteName, webUrl, sharePointAssessment };
  }

  function resourceCell(row: InventoryResource, column: ResourceColumnKey, context: ReturnType<typeof resourceContext>): ReactNode {
    const label = RESOURCE_COLUMN_OPTIONS.find((entry) => entry.key === column)?.label || column;
    const { provider, resourceType, exposure, siteId, siteName, webUrl, sharePointAssessment } = context;
    if (column === "connection") {
      return (
        <ConnectionCell
          label={row.name}
          onCopy={copyExactValue}
          target={resourceConnectionTarget({
            endpointKey: row.endpoint_key,
            hostname: row.hostname,
            provider,
            resourceType,
            shareType: row.share_type,
            resourceName: row.name,
            webUrl: row.web_url,
          })}
        />
      );
    }
    if (column === "assessment") {
      if (!sharePointAssessment) return <span className="inventory-assessment-unavailable">See observed access</span>;
      return (
        <SharePointAssessmentCell
          assessment={sharePointAssessment}
          label={row.name}
          onDetails={() => setSelectedSharePointAssessment({
            kind: "resource",
            title: row.name,
            runName: row.run_name,
            assessment: sharePointAssessment,
            canonicalUrl: webUrl,
            resource: row,
          })}
          onViewItems={() => viewCollectedResourceItems(row)}
        />
      );
    }
    if (column === "existence_status") {
      return <InventoryCell text={sharePointAssessment?.availability.label || "—"} label={label} badge={sharePointAssessment?.availability.tone || "neutral"} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    }
    if (column === "lifecycle_status") {
      return <InventoryCell text={sharePointAssessment?.lifecycle.label || "—"} label={label} badge={sharePointAssessment?.lifecycle.tone || "neutral"} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    }
    if (column === "content_status") {
      const status = sharePointAssessment?.content;
      return <InventoryCell text={status?.label || "—"} label={label} badge={status?.tone || "neutral"} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    }
    if (column === "file_count") return <InventoryCell text={sharePointAssessment?.fileCount?.toLocaleString() || "—"} filterValue={sharePointAssessment?.fileCount == null ? "" : String(sharePointAssessment.fileCount)} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "folder_count") return <InventoryCell text={sharePointAssessment?.folderCount?.toLocaleString() || "—"} filterValue={sharePointAssessment?.folderCount == null ? "" : String(sharePointAssessment.folderCount)} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "archived_file_count") return <InventoryCell text={sharePointAssessment?.archivedFileCount?.toLocaleString() || "—"} filterValue={sharePointAssessment?.archivedFileCount == null ? "" : String(sharePointAssessment.archivedFileCount)} label={label} badge={sharePointAssessment?.archivedFileCount ? "warning" : "neutral"} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "reactivating_file_count") return <InventoryCell text={sharePointAssessment?.reactivatingFileCount?.toLocaleString() || "—"} filterValue={sharePointAssessment?.reactivatingFileCount == null ? "" : String(sharePointAssessment.reactivatingFileCount)} label={label} badge={sharePointAssessment?.reactivatingFileCount ? "warning" : "neutral"} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "active_file_count") return <InventoryCell text={sharePointAssessment?.activeFileCount?.toLocaleString() || "—"} filterValue={sharePointAssessment?.activeFileCount == null ? "" : String(sharePointAssessment.activeFileCount)} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "unknown_file_archive_count") return <InventoryCell text={sharePointAssessment?.unknownFileArchiveCount?.toLocaleString() || "—"} filterValue={sharePointAssessment?.unknownFileArchiveCount == null ? "" : String(sharePointAssessment.unknownFileArchiveCount)} label={label} badge={sharePointAssessment?.unknownFileArchiveCount ? "warning" : "neutral"} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "total_size_bytes") return <InventoryCell text={sharePointAssessment?.totalSizeBytes == null ? "—" : formatAssessmentBytes(sharePointAssessment.totalSizeBytes)} filterValue={sharePointAssessment?.totalSizeBytes == null ? "" : String(sharePointAssessment.totalSizeBytes)} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "name") return <InventoryCell text={row.name} label={label} filterField="share" onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "provider") return <InventoryCell content={<ProviderBadge provider={provider} />} text={providerLabel(provider)} filterField="provider" filterValue={provider} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "assessment_scope") return assessmentScopeCell(row.run_id, label);
    if (column === "resource_type") return <InventoryCell text={resourceTypeLabel(resourceType)} filterField="resource_type" filterValue={resourceType} label={label} badge="neutral" onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "exposure") return exposure ? <InventoryCell content={<ExposureBadge evidence={row.exposure_evidence} exposure={exposure} />} text={exposureLabel(exposure)} filterField="exposure" filterValue={exposure} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} /> : <InventoryCell text="—" label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "access_level") {
      return (
        <AccessEvidenceSummaryCell
          compatibilityAccess={row.access_level}
          onFilterCompatibility={(value, negated) => applyCellFilter("access", value, negated)}
          onOpen={() => setSelectedAccessEvidence({
            runId: row.run_id,
            resourceId: row.id,
            resourceName: row.name,
          })}
          resourceName={row.name}
          summary={row.access_evidence_summary}
        />
      );
    }
    if (column === "endpoint_key") return <InventoryCell text={row.endpoint_key} label={label} filterField="endpoint" filterScopeLabel="endpoint key, hostname, or IP" mono onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "hostname") return <InventoryCell text={siteName || row.hostname || "—"} label={label} filterField="endpoint" filterScopeLabel="site or host" onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "item_count") return <InventoryCell text={row.item_count.toLocaleString()} filterValue={String(row.item_count)} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "run_name") return <InventoryCell text={row.run_name} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "run_id") return <InventoryCell text={row.run_id} label={label} mono onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "web_url") return webUrl ? <InventoryCell content={<a className="inventory-external-link" href={webUrl} rel="noreferrer" target="_blank">Open resource <span aria-hidden="true">↗</span></a>} text={webUrl} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} /> : <InventoryCell text={row.web_url ? "Unsafe URL blocked" : "—"} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "provider_resource_id") return <InventoryCell text={row.provider_resource_id || "—"} label={label} mono onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "site_id") return <InventoryCell text={siteId || "—"} label={label} mono onFilter={applyCellFilter} onCopy={copyExactValue} />;
    return <InventoryCell text={row.remark || "—"} label={label} filterField="search" filterScopeLabel="any searchable resource field" onFilter={applyCellFilter} onCopy={copyExactValue} />;
  }

  function endpointContext(row: InventoryEndpoint) {
    const requestedTarget = metadataString(row.metadata, "requested_target", "requestedTarget");
    const siteName = metadataString(row.metadata, "display_name", "displayName", "site_name", "siteName", "name") || requestedTarget;
    const rawWebUrl = metadataString(row.metadata, "web_url", "webUrl");
    const webUrl = safeExternalUrl(rawWebUrl);
    const siteId = metadataString(row.metadata, "site_id", "siteId");
    const provider = normalizedProvider(row.provider, metadataString(row.metadata, "provider"), siteId ? "sharepoint" : "network");
    const tenantId = metadataString(row.metadata, "tenant_id", "tenantId");
    const collectionContext = contexts.get(row.run_id);
    const sharePointAssessment = provider === "sharepoint"
      ? deriveSharePointAssessment({
          scope: "endpoint",
          metadata: row.metadata,
          itemCount: row.item_count,
          collectionContext,
        })
      : null;
    return { requestedTarget, siteName, rawWebUrl, webUrl, siteId, provider, tenantId, sharePointAssessment };
  }

  function endpointCell(row: InventoryEndpoint, column: EndpointColumnKey, context: ReturnType<typeof endpointContext>): ReactNode {
    const label = ENDPOINT_COLUMN_OPTIONS.find((entry) => entry.key === column)?.label || column;
    const { requestedTarget, siteName, rawWebUrl, webUrl, siteId, provider, tenantId, sharePointAssessment } = context;
    if (column === "connection") {
      return (
        <ConnectionCell
          label={siteName || row.hostname || row.endpoint_key}
          onCopy={copyExactValue}
          target={endpointConnectionTarget({
            endpointKey: row.endpoint_key,
            hostname: row.hostname,
            ip: row.ip,
            provider,
            webUrl: rawWebUrl,
          })}
        />
      );
    }
    if (column === "assessment") {
      if (!sharePointAssessment) return <span className="inventory-assessment-unavailable">Not applicable</span>;
      return (
        <SharePointAssessmentCell
          assessment={sharePointAssessment}
          label={siteName || row.endpoint_key}
          onDetails={() => setSelectedSharePointAssessment({
            kind: "endpoint",
            title: siteName || row.endpoint_key,
            runName: row.run_name,
            assessment: sharePointAssessment,
            canonicalUrl: webUrl,
            resource: null,
          })}
        />
      );
    }
    if (column === "existence_status") {
      return <InventoryCell text={sharePointAssessment?.availability.label || "—"} label={label} badge={sharePointAssessment?.availability.tone || "neutral"} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    }
    if (column === "lifecycle_status") {
      return <InventoryCell text={sharePointAssessment?.lifecycle.label || "—"} label={label} badge={sharePointAssessment?.lifecycle.tone || "neutral"} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    }
    if (column === "endpoint_key") return <InventoryCell text={row.endpoint_key} label={label} filterField="endpoint" filterScopeLabel="endpoint key, hostname, or IP" mono onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "provider") return <InventoryCell content={<ProviderBadge provider={provider} />} text={providerLabel(provider)} filterField={provider === "network" ? undefined : "provider"} filterValue={provider} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "assessment_scope") return assessmentScopeCell(row.run_id, label);
    if (column === "site_name") return <InventoryCell text={siteName || row.hostname || "—"} label={label} filterField="endpoint" filterScopeLabel="site or endpoint" onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "web_url") return webUrl ? <InventoryCell content={<a className="inventory-external-link" href={webUrl} rel="noreferrer" target="_blank">Open site <span aria-hidden="true">↗</span></a>} text={webUrl} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} /> : <InventoryCell text={rawWebUrl ? "Unsafe URL blocked" : "—"} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "site_id") return <InventoryCell text={siteId || "—"} label={label} mono onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "tenant_id") return <InventoryCell text={tenantId || "—"} label={label} mono onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "hostname") return <InventoryCell text={row.hostname || "—"} label={label} filterField="endpoint" filterScopeLabel="endpoint key, hostname, or IP" onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "ip") return <InventoryCell text={row.ip || "—"} label={label} filterField="endpoint" filterScopeLabel="endpoint key, hostname, or IP" mono onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "domain") return <InventoryCell text={row.domain || "—"} label={label} filterField="search" filterScopeLabel="any searchable source field" onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "smb_signing") return <InventoryCell text={row.smb_signing || "—"} label={label} badge={row.smb_signing?.toLowerCase() === "required" ? "positive" : "neutral"} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "resource_count") return <InventoryCell text={row.resource_count.toLocaleString()} filterValue={String(row.resource_count)} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "item_count") return <InventoryCell text={row.item_count.toLocaleString()} filterValue={String(row.item_count)} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    if (column === "run_name") return <InventoryCell text={row.run_name} label={label} onFilter={applyCellFilter} onCopy={copyExactValue} />;
    return <InventoryCell text={row.run_id} label={label} mono onFilter={applyCellFilter} onCopy={copyExactValue} />;
  }


  if (props.tab === "items") {
    const { rows: items, columns: itemColumns, onToggleColumn: toggleItemColumn } = props;
    return (
      <table className="inventory-table">
        <caption className="sr-only">Files and folders in the selected inventory scope</caption>
        <thead><tr>{itemColumns.map((column) => <th key={column} scope="col"><span>{ITEM_COLUMN_OPTIONS.find((entry) => entry.key === column)?.label || column}</span>{itemColumns.length > 1 ? <button aria-label={`Hide ${column} column`} onClick={() => toggleItemColumn(column)} title="Hide column" type="button">×</button> : null}</th>)}</tr></thead>
        <tbody>
          {items.map((row) => {
            const context = itemContext(row);
            return (
              <tr className={row.deleted ? "is-deleted" : undefined} key={`${row.run_id}-${row.id}`}>
                {itemColumns.map((column) => <td key={column}>{itemCell(row, column, context)}</td>)}
              </tr>
            );
          })}
        </tbody>
      </table>
    );
  }
  if (props.tab === "resources") {
    const { rows: resources, columns: resourceColumns, onToggleColumn: toggleResourceColumn } = props;
    return (
      <table className="inventory-table">
        <caption className="sr-only">Shares, exports, and document libraries in the selected inventory scope</caption>
        <thead><tr>{resourceColumns.map((column) => <th key={column} scope="col"><span>{RESOURCE_COLUMN_OPTIONS.find((entry) => entry.key === column)?.label || column}</span>{resourceColumns.length > 1 ? <button aria-label={`Hide ${column} column`} onClick={() => toggleResourceColumn(column)} title="Hide column" type="button">×</button> : null}</th>)}</tr></thead>
        <tbody>
          {resources.map((row) => {
            const context = resourceContext(row);
            return (
              <tr className={selectedAccessEvidence?.runId === row.run_id && selectedAccessEvidence.resourceId === row.id ? "is-selected" : undefined} key={`${row.run_id}-${row.id}`}>
                {resourceColumns.map((column) => <td key={column}>{resourceCell(row, column, context)}</td>)}
              </tr>
            );
          })}
        </tbody>
      </table>
    );
  }
  if (props.tab === "endpoints") {
    const { rows: endpoints, columns: endpointColumns, onToggleColumn: toggleEndpointColumn } = props;
    return (
      <table className="inventory-table">
        <caption className="sr-only">SharePoint sites and network endpoints in the selected inventory scope</caption>
        <thead><tr>{endpointColumns.map((column) => <th key={column} scope="col"><span>{ENDPOINT_COLUMN_OPTIONS.find((entry) => entry.key === column)?.label || column}</span>{endpointColumns.length > 1 ? <button aria-label={`Hide ${column} column`} onClick={() => toggleEndpointColumn(column)} title="Hide column" type="button">×</button> : null}</th>)}</tr></thead>
        <tbody>
          {endpoints.map((row) => {
            const context = endpointContext(row);
            return (
              <tr key={`${row.run_id}-${row.id}`}>
                {endpointColumns.map((column) => <td key={column}>{endpointCell(row, column, context)}</td>)}
              </tr>
            );
          })}
        </tbody>
      </table>
    );
  }
  return null;
}
