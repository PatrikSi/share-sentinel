import type { AccessCapabilities } from "@/components/access-capability-cell";
import type { AccessEvidenceSummary } from "@/lib/access-evidence";
import type { SharePointAssessment } from "@/lib/inventory-assessment";
import type { InventoryQueryField } from "@/lib/inventory-query";
import type { CollectionContext, ProviderMetadata } from "@/lib/provider-context";

export type RunOption = { id: string; name: string; status: string; created_at: string; collection_context?: CollectionContext | null };
export type ExtensionFacet = { ext: string; count: number };
export type InventoryStats = { runs_ingesting?: number };

export type InventoryItem = {
  id: number;
  run_id: string;
  run_name: string;
  endpoint_key: string;
  hostname: string | null;
  ip: string | null;
  endpoint_metadata?: ProviderMetadata | null;
  resource_name: string;
  access_level: string;
  access_capabilities: AccessCapabilities | null;
  share_type: string;
  resource_type?: string | null;
  provider?: string | null;
  path: string;
  name: string;
  is_dir: boolean;
  size_bytes?: number | null;
  allocation_size_bytes?: number | null;
  mtime?: string | null;
  created_at?: string | null;
  accessed_at?: string | null;
  changed_at?: string | null;
  file_attributes?: string[] | null;
  provider_item_id?: string | null;
  provider_parent_id?: string | null;
  web_url?: string | null;
  mime_type?: string | null;
  deleted?: boolean;
  metadata?: ProviderMetadata | null;
  exposure?: string | null;
  exposure_evidence?: ProviderMetadata | null;
};

export type InventoryResource = {
  id: number;
  run_id: string;
  run_name: string;
  endpoint_key: string;
  hostname: string | null;
  endpoint_metadata?: ProviderMetadata | null;
  name: string;
  remark: string | null;
  access_level: string;
  access_capabilities: AccessCapabilities | null;
  access_evidence_summary?: AccessEvidenceSummary | null;
  share_type: string;
  resource_type?: string | null;
  provider?: string | null;
  provider_resource_id?: string | null;
  web_url?: string | null;
  metadata?: ProviderMetadata | null;
  exposure?: string | null;
  exposure_evidence?: ProviderMetadata | null;
  item_count: number;
};

export type InventoryEndpoint = {
  id: number;
  run_id: string;
  run_name: string;
  endpoint_key: string;
  ip: string | null;
  hostname: string | null;
  domain: string | null;
  smb_signing: string | null;
  provider?: string | null;
  metadata?: ProviderMetadata | null;
  resource_count: number;
  item_count: number;
};

export type Tab = "items" | "resources" | "endpoints";

export type ItemColumnKey =
  | "connection"
  | "path"
  | "name"
  | "resource_name"
  | "provider"
  | "assessment_scope"
  | "resource_type"
  | "exposure"
  | "share_type"
  | "access_level"
  | "endpoint_key"
  | "hostname"
  | "ip"
  | "run_name"
  | "run_id"
  | "is_dir"
  | "size_bytes"
  | "allocation_size_bytes"
  | "mtime"
  | "created_at"
  | "accessed_at"
  | "changed_at"
  | "file_attributes"
  | "web_url"
  | "mime_type"
  | "provider_item_id"
  | "provider_parent_id"
  | "site_id"
  | "drive_id"
  | "file_archive_status"
  | "deleted";
export type ResourceColumnKey =
  | "connection"
  | "name"
  | "assessment"
  | "existence_status"
  | "lifecycle_status"
  | "content_status"
  | "file_count"
  | "folder_count"
  | "archived_file_count"
  | "reactivating_file_count"
  | "active_file_count"
  | "unknown_file_archive_count"
  | "total_size_bytes"
  | "provider"
  | "assessment_scope"
  | "resource_type"
  | "exposure"
  | "access_level"
  | "endpoint_key"
  | "hostname"
  | "item_count"
  | "run_name"
  | "run_id"
  | "remark"
  | "web_url"
  | "provider_resource_id"
  | "site_id";
export type EndpointColumnKey =
  | "connection"
  | "endpoint_key"
  | "assessment"
  | "existence_status"
  | "lifecycle_status"
  | "provider"
  | "assessment_scope"
  | "site_name"
  | "web_url"
  | "site_id"
  | "tenant_id"
  | "hostname"
  | "ip"
  | "domain"
  | "smb_signing"
  | "resource_count"
  | "item_count"
  | "run_name"
  | "run_id";
export type QueryFilterReflection = {
  value: string;
  modeLabel: string | null;
  summary: string | null;
  selectValue: string;
};
export type CellFilterField = InventoryQueryField | null;
export type SelectedSharePointAssessment = {
  kind: "endpoint" | "resource";
  title: string;
  runName: string;
  assessment: SharePointAssessment;
  canonicalUrl: string | null;
  resource: InventoryResource | null;
};
export type SelectedAccessEvidence = {
  runId: string;
  resourceId: number;
  resourceName: string;
};


export const DEFAULT_ITEM_COLUMNS: ItemColumnKey[] = ["path", "name", "is_dir", "connection", "provider", "resource_name", "access_level", "exposure", "size_bytes", "mtime", "run_name"];
export const DEFAULT_RESOURCE_COLUMNS: ResourceColumnKey[] = ["name", "connection", "assessment", "provider", "resource_type", "exposure", "access_level", "hostname", "item_count", "run_name"];
export const DEFAULT_ENDPOINT_COLUMNS: EndpointColumnKey[] = ["endpoint_key", "connection", "assessment", "provider", "site_name", "hostname", "resource_count", "item_count", "run_name"];

export const ITEM_COLUMN_OPTIONS: Array<{ key: ItemColumnKey; label: string }> = [
  { key: "connection", label: "Connection" },
  { key: "path", label: "Path" },
  { key: "name", label: "Name" },
  { key: "resource_name", label: "Share / Library" },
  { key: "provider", label: "Source" },
  { key: "assessment_scope", label: "Assessment Scope" },
  { key: "resource_type", label: "Resource Type" },
  { key: "exposure", label: "Exposure" },
  { key: "share_type", label: "Legacy Share Type" },
  { key: "access_level", label: "Observed Access" },
  { key: "endpoint_key", label: "Endpoint Key" },
  { key: "hostname", label: "Site / Host" },
  { key: "ip", label: "IP" },
  { key: "run_name", label: "Run Name" },
  { key: "run_id", label: "Run ID" },
  { key: "is_dir", label: "Type" },
  { key: "size_bytes", label: "Size" },
  { key: "allocation_size_bytes", label: "Allocated Size" },
  { key: "mtime", label: "Modified" },
  { key: "created_at", label: "Created" },
  { key: "accessed_at", label: "Last Accessed" },
  { key: "changed_at", label: "Metadata Changed" },
  { key: "file_attributes", label: "Attributes" },
  { key: "web_url", label: "Canonical URL" },
  { key: "mime_type", label: "MIME Type" },
  { key: "provider_item_id", label: "Provider Item ID" },
  { key: "provider_parent_id", label: "Provider Parent ID" },
  { key: "site_id", label: "SharePoint Site ID" },
  { key: "drive_id", label: "SharePoint Drive ID" },
  { key: "file_archive_status", label: "File Archive State" },
  { key: "deleted", label: "Deleted" },
];
export const RESOURCE_COLUMN_OPTIONS: Array<{ key: ResourceColumnKey; label: string }> = [
  { key: "connection", label: "Connection" },
  { key: "name", label: "Share / Library" },
  { key: "assessment", label: "Assessment" },
  { key: "existence_status", label: "Existence" },
  { key: "lifecycle_status", label: "Lifecycle" },
  { key: "content_status", label: "Content State" },
  { key: "file_count", label: "Files" },
  { key: "folder_count", label: "Folders" },
  { key: "archived_file_count", label: "Archived Files" },
  { key: "reactivating_file_count", label: "Reactivating Files" },
  { key: "active_file_count", label: "Files Not Archived" },
  { key: "unknown_file_archive_count", label: "Unknown File Archive State" },
  { key: "total_size_bytes", label: "Total Size" },
  { key: "provider", label: "Source" },
  { key: "assessment_scope", label: "Assessment Scope" },
  { key: "resource_type", label: "Resource Type" },
  { key: "exposure", label: "Exposure" },
  { key: "access_level", label: "Access Evidence" },
  { key: "endpoint_key", label: "Endpoint Key" },
  { key: "hostname", label: "Site / Host" },
  { key: "item_count", label: "Items" },
  { key: "run_name", label: "Run Name" },
  { key: "run_id", label: "Run ID" },
  { key: "remark", label: "Remark" },
  { key: "web_url", label: "Canonical URL" },
  { key: "provider_resource_id", label: "Provider Resource ID" },
  { key: "site_id", label: "SharePoint Site ID" },
];
export const ENDPOINT_COLUMN_OPTIONS: Array<{ key: EndpointColumnKey; label: string }> = [
  { key: "connection", label: "Connection" },
  { key: "endpoint_key", label: "Source Key" },
  { key: "assessment", label: "Assessment" },
  { key: "existence_status", label: "Existence" },
  { key: "lifecycle_status", label: "Lifecycle" },
  { key: "provider", label: "Source" },
  { key: "assessment_scope", label: "Assessment Scope" },
  { key: "site_name", label: "Site / Host" },
  { key: "web_url", label: "Canonical URL" },
  { key: "site_id", label: "SharePoint Site ID" },
  { key: "tenant_id", label: "Tenant ID" },
  { key: "hostname", label: "Hostname / Domain" },
  { key: "ip", label: "IP" },
  { key: "domain", label: "Domain" },
  { key: "smb_signing", label: "Signing" },
  { key: "resource_count", label: "Resources" },
  { key: "item_count", label: "Items" },
  { key: "run_name", label: "Run Name" },
  { key: "run_id", label: "Run ID" },
];
