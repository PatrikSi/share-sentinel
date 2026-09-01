import { LatestQueryStatus } from "@/lib/use-latest-query";

export function EvidenceValue({ value, status }: { value: number | null | undefined; status: LatestQueryStatus }) {
  if (status === "idle" || status === "loading") return <span aria-label="Loading evidence">…</span>;
  if (status === "unavailable") return <>Unavailable</>;
  if (value !== null && value !== undefined) return <>{value.toLocaleString()}</>;
  if (status === "refreshing") return <span aria-label="Refreshing evidence">…</span>;
  return <>Unavailable</>;
}
