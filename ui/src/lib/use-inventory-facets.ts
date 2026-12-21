import { useEffect, useLayoutEffect, useRef, useState } from "react";

import { apiFetch } from "@/lib/api";
import { inventoryRequestDenied, type InventoryListingLoader } from "@/lib/use-inventory-listing";
import type { ExtensionFacet } from "@/lib/inventory-view";

type Facets = { request: string; items: ExtensionFacet[]; countsLowerBound: boolean; error: string | null };

/** Facets belong to project/run/security scope, never listing filters/cursors. */
export function useInventoryFacets({
  projectId, runIds, generation, enabled, onAccessDenied, loader = apiFetch,
}: {
  projectId: string;
  runIds: string;
  generation: number;
  enabled: boolean;
  onAccessDenied: (message: string) => void;
  loader?: InventoryListingLoader;
}) {
  const activation = JSON.stringify([projectId, runIds, generation, enabled]);
  const epoch = useRef({ key: "", value: 0 });
  if (epoch.current.key !== activation) epoch.current = { key: activation, value: epoch.current.value + 1 };
  const request = JSON.stringify([activation, epoch.current.value]);
  const mounted = useRef(true);
  const current = useRef(request);
  current.current = request;
  const notifyDenied = useRef(onAccessDenied);
  notifyDenied.current = onAccessDenied;
  const [result, setResult] = useState<Facets>({ request: "", items: [], countsLowerBound: false, error: null });
  const visible = enabled && result.request === request ? result : null;

  useLayoutEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => {
    if (!enabled || !projectId) return;
    const controller = new AbortController();
    const active = () => mounted.current && !controller.signal.aborted && current.current === request;
    const query = new URLSearchParams({ limit: "100" });
    if (runIds) query.set("run_ids", runIds);
    Promise.resolve().then(() => active() ? loader(`/projects/${projectId}/inventory/extensions?${query}`, { signal: controller.signal }) : null)
      .then((value) => {
        if (!active()) return;
        if (!value || typeof value !== "object") throw new Error("Extension counts were unavailable.");
        const data = value as { items?: unknown; counts_are_lower_bounds?: unknown };
        if (!Array.isArray(data.items) || data.items.length > 100 || data.items.some((item) =>
          !item || typeof item !== "object" || typeof item.ext !== "string"
          || typeof item.count !== "number" || !Number.isFinite(item.count) || item.count < 0)) {
          throw new Error("Extension counts did not contain a valid bounded response.");
        }
        setResult({ request, items: data.items as ExtensionFacet[], countsLowerBound: data.counts_are_lower_bounds === true, error: null });
      })
      .catch((error: unknown) => {
        if (!active()) return;
        const message = error instanceof Error ? error.message : "Extension counts were unavailable.";
        setResult({ request, items: [], countsLowerBound: false, error: message });
        if (inventoryRequestDenied(error)) notifyDenied.current(message);
      });
    return () => controller.abort();
  }, [request, enabled, loader]);

  return { extensions: visible?.items || [], countsLowerBound: visible?.countsLowerBound || false, error: visible?.error || null };
}
