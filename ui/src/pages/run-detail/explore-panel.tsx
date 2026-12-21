import { AccessEvidenceSummaryCell } from "@/components/access-evidence-summary";
import { ExposureBadge, ProviderBadge } from "@/components/provider-context";
import { StatusBanner } from "@/components/status-banner";
import {
  exposureLabel,
  metadataString,
  normalizedProvider,
  resourceTypeLabel,
  safeExternalUrl,
} from "@/lib/provider-context";
import { CursorPager } from "./cursor-pager";
import { ItemResultCard } from "./item-result-card";
import type { RunBrowserController } from "./use-run-browser";

export function RunExplorePanel({
  browser,
  onRetry,
  onOpenEvidence,
}: {
  browser: RunBrowserController;
  onRetry: () => void;
  onOpenEvidence: (id: number) => void;
}) {
  const {
    endpointSearch,
    setEndpointSearch,
    endpointsBusy,
    endpointsError,
    endpoints,
    selectedEndpoint,
    selectEndpoint,
    endpointPage,
    firstEndpoint,
    endpointNotice,
    canNextEndpoint,
    canPreviousEndpoint,
    nextEndpoint,
    previousEndpoint,
    resourcesLoading,
    resourcesError,
    resources,
    selectedResource,
    setSelectedResource,
    resourcePage,
    firstResource,
    resourceNotice,
    canNextResource,
    canPreviousResource,
    nextResource,
    previousResource,
    itemsBusy,
    itemsError,
    items,
    itemSearch,
    setItemSearch,
    pathPrefix,
    setPathPrefix,
    selectedResourceRecord,
    itemPage,
    firstItem,
    itemNotice,
    canNextItem,
    canPreviousItem,
    nextItem,
    previousItem,
  } = browser;
  return (
    <>
      {browser.accessError ? (
        <StatusBanner tone="error" title="Run access could not be confirmed">
          <p>{browser.accessError}</p>
          <p className="mt-1">
            Previously displayed inventory has been withdrawn. Retry to make a fresh access check.
          </p>
          <button
            className="mt-2 rounded-md border border-current px-3 py-2 text-xs font-semibold"
            onClick={onRetry}
            type="button"
          >
            Retry run access
          </button>
        </StatusBanner>
      ) : null}
      {!browser.accessError ? (
        <div
          aria-labelledby="run-tab-explore"
          className="workspace-section grid gap-4 xl:grid-cols-[minmax(250px,0.8fr)_minmax(280px,1fr)_minmax(340px,1.3fr)]"
          id="run-panel-explore"
          role="tabpanel"
          tabIndex={0}
        >
          <div aria-busy={endpointsBusy} className="workspace-card">
            <div className="mb-3 flex items-center justify-between gap-2">
              <div>
                <h2 className="text-lg font-semibold">Sites & Endpoints</h2>
                <p className="mt-1 text-xs text-muted">
                  Choose a SharePoint site or network host to load its resources.
                </p>
              </div>
              <input
                aria-label="Search sites and endpoints in this run"
                className="w-44 rounded-2xl border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-900"
                placeholder="Search site or endpoint"
                value={endpointSearch}
                onChange={(event) => setEndpointSearch(event.target.value)}
              />
            </div>
            <CursorPager
              busy={endpointsBusy}
              canNext={canNextEndpoint}
              canPrevious={canPreviousEndpoint}
              label="Site and endpoint inventory"
              onNext={nextEndpoint}
              onPrevious={previousEndpoint}
              page={endpointPage}
              onFirst={firstEndpoint}
              notice={endpointNotice}
            />
            {endpointsError ? (
              <StatusBanner tone="error" title="Sites and endpoints unavailable">
                <p>{endpointsError}</p>
                <p className="mt-1">No source result is being shown. Retrying is safe.</p>
                <button
                  className="mt-2 rounded-md border border-current px-3 py-2 text-xs font-semibold"
                  onClick={onRetry}
                  type="button"
                >
                  Retry sources
                </button>
              </StatusBanner>
            ) : null}
            {endpointsBusy ? (
              <p className="text-sm text-muted" role="status">
                Updating source inventory…
              </p>
            ) : null}
            {!endpointsBusy && !endpointsError && endpoints.length === 0 ? (
              <p className="text-sm text-muted">No sites or endpoints match this run search.</p>
            ) : null}
            <ul className="max-h-[520px] space-y-2 overflow-auto">
              {endpoints.map((endpoint) => {
                const siteName = metadataString(
                  endpoint.metadata,
                  "display_name",
                  "displayName",
                  "site_name",
                  "siteName",
                  "name",
                );
                const rawWebUrl = metadataString(endpoint.metadata, "web_url", "webUrl");
                const webUrl = safeExternalUrl(rawWebUrl);
                const siteId = metadataString(endpoint.metadata, "site_id", "siteId");
                const provider = normalizedProvider(
                  endpoint.provider,
                  metadataString(endpoint.metadata, "provider"),
                  siteId ? "sharepoint" : "network",
                );
                return (
                  <li
                    className={`overflow-hidden rounded-2xl border ${selectedEndpoint === endpoint.id ? "border-emerald-600 bg-emerald-50 dark:bg-emerald-900/20" : "border-slate-300 dark:border-slate-700"}`}
                    key={endpoint.id}
                  >
                    <button
                      className="w-full px-3 py-3 text-left text-xs hover:bg-slate-100 dark:hover:bg-slate-800"
                      onClick={() => selectEndpoint(endpoint.id)}
                      type="button"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-semibold">
                          {siteName || endpoint.hostname || endpoint.endpoint_key}
                        </span>
                        <ProviderBadge provider={provider} />
                      </div>
                      <div className="mt-1 break-all font-mono text-[11px] text-muted">
                        {endpoint.endpoint_key}
                      </div>
                      <div className="mt-1 text-muted">
                        {(endpoint.hostname || endpoint.ip || "No network address") +
                          (endpoint.smb_signing ? ` • signing:${endpoint.smb_signing}` : "")}
                      </div>
                      {siteId ? (
                        <div className="mt-1 truncate text-muted" title={siteId}>
                          Site ID: {siteId}
                        </div>
                      ) : null}
                    </button>
                    {webUrl ? (
                      <a
                        className="block border-t border-slate-200 px-3 py-2 text-xs font-semibold text-sky-700 hover:bg-sky-50 dark:border-slate-700 dark:text-sky-300 dark:hover:bg-sky-900/20"
                        href={webUrl}
                        rel="noreferrer"
                        target="_blank"
                      >
                        {provider === "sharepoint" ? "Open SharePoint site" : "Open source"}{" "}
                        <span aria-hidden="true">↗</span>
                      </a>
                    ) : rawWebUrl ? (
                      <p className="border-t border-slate-200 px-3 py-2 text-xs font-semibold text-amber-700 dark:border-slate-700 dark:text-amber-300">
                        Unsafe external URL blocked.
                      </p>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          </div>

          <div aria-busy={resourcesLoading} className="workspace-card">
            <div className="mb-3">
              <h2 className="text-lg font-semibold">Resources</h2>
              <p className="mt-1 text-xs text-muted">
                Select a share, export, or document library to inspect its items.
              </p>
            </div>
            <CursorPager
              busy={resourcesLoading}
              canNext={canNextResource}
              canPrevious={canPreviousResource}
              label="Resource inventory"
              onNext={nextResource}
              onPrevious={previousResource}
              page={resourcePage}
              onFirst={firstResource}
              notice={resourceNotice}
            />
            {resourcesError ? (
              <StatusBanner tone="error" title="Resources unavailable">
                <p>{resourcesError}</p>
                <p className="mt-1">No resource result is being shown. Retrying is safe.</p>
                <button
                  className="mt-2 rounded-md border border-current px-3 py-2 text-xs font-semibold"
                  onClick={onRetry}
                  type="button"
                >
                  Retry resources
                </button>
              </StatusBanner>
            ) : null}
            {resourcesLoading ? (
              <p className="text-sm text-muted" role="status">
                Loading resources for the selected site or endpoint…
              </p>
            ) : null}
            {!selectedEndpoint && !endpointsBusy && !endpointsError ? (
              <p className="text-sm text-muted">
                Select a site or endpoint to inspect its resources.
              </p>
            ) : null}
            {selectedEndpoint && !resourcesLoading && !resourcesError && resources.length === 0 ? (
              <p className="text-sm text-muted">
                No resources were returned for the selected source.
              </p>
            ) : null}
            <ul className="max-h-[520px] space-y-2 overflow-auto">
              {resources.map((resource) => {
                const provider = normalizedProvider(
                  resource.provider,
                  resource.share_type,
                  resource.resource_type,
                );
                const resourceType =
                  resource.resource_type ||
                  (provider === "sharepoint" ? "sharepoint_library" : `${provider}_share`);
                const exposure = resource.exposure || (provider === "sharepoint" ? "UNKNOWN" : null);
                const webUrl = safeExternalUrl(resource.web_url);
                return (
                  <li
                    className={`overflow-hidden rounded-2xl border text-xs ${
                      selectedResource === resource.id
                        ? "border-emerald-600 bg-emerald-50 dark:bg-emerald-900/20"
                        : "border-slate-300 dark:border-slate-700"
                    }`}
                    key={resource.id}
                  >
                    <button
                      className="w-full px-3 py-3 text-left hover:bg-slate-100 dark:hover:bg-slate-800"
                      onClick={() => setSelectedResource(resource.id)}
                      type="button"
                    >
                      <span className="flex flex-wrap items-center justify-between gap-2">
                        <strong>{resource.name}</strong>
                        <ProviderBadge provider={provider} />
                      </span>
                      <span className="mt-1 block text-muted">
                        {resourceTypeLabel(resourceType)}
                      </span>
                      {resource.provider_resource_id ? (
                        <span
                          className="mt-1 block truncate font-mono text-[11px] text-muted"
                          title={resource.provider_resource_id}
                        >
                          ID: {resource.provider_resource_id}
                        </span>
                      ) : null}
                      {resource.remark ? (
                        <span className="mt-1 block text-muted">{resource.remark}</span>
                      ) : null}
                    </button>
                    <div className="space-y-2 border-t border-slate-200 bg-white/70 px-3 py-2 dark:border-slate-700 dark:bg-slate-950/30">
                      {exposure ? (
                        <div className="flex flex-wrap items-center gap-2">
                          <ExposureBadge evidence={resource.exposure_evidence} exposure={exposure} />
                          <span className="text-[11px] text-muted">{exposureLabel(exposure)}</span>
                        </div>
                      ) : null}
                      <AccessEvidenceSummaryCell
                        compatibilityAccess={resource.access_level}
                        onOpen={() => onOpenEvidence(resource.id)}
                        resourceName={resource.name}
                        summary={resource.access_evidence_summary}
                      />
                      {webUrl ? (
                        <a
                          className="inline-flex text-xs font-semibold text-sky-700 underline underline-offset-2 dark:text-sky-300"
                          href={webUrl}
                          rel="noreferrer"
                          target="_blank"
                        >
                          Open resource{" "}
                          <span aria-hidden="true" className="ml-1">
                            ↗
                          </span>
                        </a>
                      ) : resource.web_url ? (
                        <p className="text-xs font-semibold text-amber-700 dark:text-amber-300">
                          Unsafe external URL blocked.
                        </p>
                      ) : null}
                    </div>
                  </li>
                );
              })}
            </ul>
          </div>

          <div aria-busy={itemsBusy} className="workspace-card">
            <div className="mb-3 grid gap-2">
              <div>
                <h2 className="text-lg font-semibold">Items</h2>
                <p className="mt-1 text-xs text-muted">
                  Filter{" "}
                  {selectedResourceRecord?.name
                    ? `${selectedResourceRecord.name} `
                    : "the selected resource "}
                  by name or canonical path prefix.
                </p>
              </div>
              <input
                aria-label="Search item names in the selected resource"
                className="rounded-2xl border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-900"
                placeholder="Search name"
                value={itemSearch}
                onChange={(event) => setItemSearch(event.target.value)}
              />
              <input
                aria-label="Filter selected resource by path prefix"
                className="rounded-2xl border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-900"
                placeholder="Path prefix (e.g. /HR/ or \\HR\\)"
                value={pathPrefix}
                onChange={(event) => setPathPrefix(event.target.value)}
              />
            </div>
            <CursorPager
              busy={itemsBusy}
              canNext={canNextItem}
              canPrevious={canPreviousItem}
              label="Resource items"
              onNext={nextItem}
              onPrevious={previousItem}
              page={itemPage}
              onFirst={firstItem}
              notice={itemNotice}
            />
            {itemsError ? (
              <StatusBanner tone="error" title="Items unavailable">
                <p>{itemsError}</p>
                <p className="mt-1">No item result is being shown. Retrying is safe.</p>
                <button
                  className="mt-2 rounded-md border border-current px-3 py-2 text-xs font-semibold"
                  onClick={onRetry}
                  type="button"
                >
                  Retry items
                </button>
              </StatusBanner>
            ) : null}
            {itemsBusy ? (
              <p className="text-sm text-muted" role="status">
                Updating items in the selected resource…
              </p>
            ) : null}
            {!selectedResource &&
            !endpointsBusy &&
            !endpointsError &&
            !resourcesLoading &&
            !resourcesError ? (
              <p className="text-sm text-muted">
                Select a resource to inspect its files and folders.
              </p>
            ) : null}
            {selectedResource && !itemsBusy && !itemsError && items.length === 0 ? (
              <p className="text-sm text-muted">No items match the current resource filters.</p>
            ) : null}
            <ul className="max-h-[420px] space-y-2 overflow-auto">
              {items.map((item) => (
                <ItemResultCard item={item} key={item.id} />
              ))}
            </ul>
          </div>
        </div>
      ) : null}
    </>
  );
}
