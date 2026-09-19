export type RunSummary = {
  endpoints?: number;
  resources?: number;
  items?: number;
  errors?: number;
  actionable_issues?: number;
  connection_observations?: number;
};

export type DiagnosticCategory = "issue" | "connection_observation" | "all";

export const CONNECTION_OBSERVATION_DESCRIPTION = "Connection attempts timed out, were refused, or could not reach a service. Older SMB timeout records may include sign-in timeouts. Counts represent diagnostic records; host availability and complete collection coverage are not established.";

export function runDiagnosticCounts(summary: RunSummary | null | undefined) {
  return {
    issues: summary?.actionable_issues ?? summary?.errors ?? 0,
    connections: summary?.connection_observations ?? 0,
  };
}

export function diagnosticCategory(value: string | null): DiagnosticCategory {
  return value === "connection_observation" || value === "all" ? value : "issue";
}
