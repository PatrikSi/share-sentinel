import { useCallback } from "react";

import { apiFetch } from "@/lib/api";
import type { ExtensionStat, ProjectStats, Run } from "@/lib/project-dashboard";
import { useLatestQuery } from "@/lib/use-latest-query";

/** Project insight lifetime is independent of run-list filters and pagination. */
export function useProjectInsights(projectId: string) {
  const statsQuery = useLatestQuery<{ projectId: string; value: ProjectStats | null } | null>(null);
  const extensionsQuery = useLatestQuery<{
    projectId: string;
    value: ExtensionStat[];
    countsAreLowerBounds: boolean;
  } | null>(null);
  const latestRunQuery = useLatestQuery<{ projectId: string; value: Run | null } | null>(null);
  const load = useCallback(async (requestedProject: string, signal?: AbortSignal) => {
    if (!requestedProject || requestedProject !== projectId || signal?.aborted) return;
    const results = await Promise.all([
      statsQuery.run(async (querySignal) => {
        const value = await apiFetch(`/projects/${requestedProject}/inventory/stats`, { signal: querySignal });
        if (!value || typeof value !== "object") throw new Error("Inventory metrics returned an invalid response.");
        return { projectId: requestedProject, value: value as ProjectStats };
      }, "Inventory metrics could not be loaded.", signal),
      extensionsQuery.run(async (querySignal) => {
        const value = await apiFetch(`/projects/${requestedProject}/inventory/extensions?limit=8`, { signal: querySignal });
        if (!Array.isArray(value?.items)) throw new Error("File-type evidence returned an invalid response.");
        return { projectId: requestedProject, value: (value.items as ExtensionStat[]).filter((entry) => !!entry.ext), countsAreLowerBounds: value.counts_are_lower_bounds === true };
      }, "The file-type breakdown could not be loaded.", signal),
      latestRunQuery.run(async (querySignal) => {
        const value = await apiFetch(`/projects/${requestedProject}/runs?limit=1`, { signal: querySignal });
        if (!Array.isArray(value?.items)) throw new Error("Latest run evidence returned an invalid response.");
        return { projectId: requestedProject, value: (value.items as Run[])[0] || null };
      }, "Latest run evidence could not be loaded.", signal),
    ]);
    const failed = results.find((result) => result.status === "error");
    return failed?.status === "error" ? failed.error : null;
  }, [projectId, statsQuery.run, extensionsQuery.run, latestRunQuery.run]);
  return { statsQuery, extensionsQuery, latestRunQuery, load };
}
