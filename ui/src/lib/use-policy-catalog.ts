import { useEffect, useMemo, useState } from "react";

import { apiFetch } from "@/lib/api";
import { authenticatedSessionIdentity, useSession, useSessionGeneration } from "@/lib/auth";
import type { FindingPolicy } from "@/lib/monitoring";
import { referenceKey, referenceQueries, type ReferenceScope } from "@/lib/reference-query";
import { REFERENCE_QUERY_REUSE } from "@/lib/runtime-config";

type CatalogState = { key: string; items: FindingPolicy[]; error: string | null; retained: boolean; confirmedAt: number | null };

export function usePolicyCatalog(projectId: string | undefined) {
  const generation = useSessionGeneration();
  const session = useSession();
  const scope = useMemo<ReferenceScope | null>(() => {
    const identity = authenticatedSessionIdentity();
    return projectId && identity ? { ...identity, projectId, kind: "finding-policy-catalog", parameters: "", snapshot: "current-catalog", schema: 1 } : null;
  }, [projectId, generation]);
  const key = scope ? referenceKey(scope) : `${projectId || ""}:${generation}`;
  const [state, setState] = useState<CatalogState>({ key: "", items: [], error: null, retained: false, confirmedAt: null });
  useEffect(() => {
    if (!projectId || session.status === "anonymous" || session.status === "error") {
      setState({ key, items: [], error: null, retained: false, confirmedAt: null });
      return;
    }
    const controller = new AbortController();
    if (scope) referenceQueries.activateProject(projectId);
    const cached = REFERENCE_QUERY_REUSE && scope ? referenceQueries.snapshot<FindingPolicy[]>(scope) : null;
    setState({ key, items: cached?.value || [], error: null, retained: !!cached, confirmedAt: cached?.confirmedAt || null });
    const load = async (signal: AbortSignal) => {
      const data = await apiFetch(`/projects/${encodeURIComponent(projectId)}/finding-policies`, { signal });
      if (!Array.isArray(data?.items) || data.items.length > 200) throw new Error("Finding policies returned an invalid reference catalog.");
      return data.items as FindingPolicy[];
    };
    // A snapshot never satisfies a read: every mount checks the current server.
    const request = REFERENCE_QUERY_REUSE && scope ? referenceQueries.request(scope, load, controller.signal) : load(controller.signal);
    request.then((items) => {
      if (!controller.signal.aborted) setState({ key, items, error: null, retained: false, confirmedAt: Date.now() });
    }).catch((caught: unknown) => {
      if (controller.signal.aborted || (caught instanceof DOMException && caught.name === "AbortError")) return;
      // Failed admission withdraws even descriptive stale choices immediately.
      setState({ key, items: [], retained: false, confirmedAt: null, error: caught instanceof Error ? caught.message : "Finding policies could not be loaded." });
    });
    return () => controller.abort();
  }, [projectId, key, scope, session.status]);
  const current = state.key === key ? state : null;
  return { policies: current?.items || [], policyError: current?.error || null, retained: current?.retained || false, confirmedAt: current?.confirmedAt || null };
}
