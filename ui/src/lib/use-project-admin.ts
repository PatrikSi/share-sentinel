import { useEffect, useState } from "react";

import { apiFetch } from "@/lib/api";
import { useSession, useSessionGeneration } from "@/lib/auth";

/** A fresh per-view permission read, never a shared authorization cache. */
export function useProjectAdmin(projectId: string | undefined) {
  const generation = useSessionGeneration();
  const session = useSession();
  const [attempt, setAttempt] = useState(0);
  const key = `${projectId || ""}:${generation}:${attempt}`;
  const [state, setState] = useState<{ key: string; role: string | null; error: string | null }>({
    key: "",
    role: null,
    error: null,
  });
  useEffect(() => {
    if (!projectId || session.status !== "authenticated") return;
    const controller = new AbortController();
    apiFetch(`/projects/${encodeURIComponent(projectId)}/my-role`, { signal: controller.signal })
      .then((data) => {
        if (!["admin", "operator", "viewer"].includes(data?.role))
          throw new Error("Project permissions returned an invalid response.");
        if (!controller.signal.aborted) setState({ key, role: data.role, error: null });
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted)
          setState({
            key,
            role: null,
            error: error instanceof Error ? error.message : "Project permissions could not be checked.",
          });
      });
    return () => controller.abort();
  }, [projectId, generation, session.status, key]);
  const current = state.key === key && session.status === "authenticated" ? state : null;
  return {
    generation,
    key,
    ready: !!current?.role,
    admin: current?.role === "admin",
    error: current?.error || null,
    retry: () => setAttempt((value) => value + 1),
  };
}
