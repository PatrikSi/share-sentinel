import { useEffect, useRef, useState } from "react";

import { StatusBanner } from "@/components/status-banner";
import { apiFetchBlob } from "@/lib/api";

export function EvidenceReportDownload({ path, kind }: { path: string; kind: "comparison" | "finding" }) {
  const [busy, setBusy] = useState<"json" | "html" | null>(null);
  const controller = useRef<AbortController | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<{ id: string; truncated: boolean } | null>(null);
  useEffect(() => {
    controller.current?.abort();
    controller.current = null;
    setBusy(null);
    setError(null);
    setResult(null);
    return () => controller.current?.abort();
  }, [path]);

  async function download(format: "json" | "html") {
    if (controller.current) return;
    const request = new AbortController();
    controller.current = request;
    setBusy(format);
    setError(null);
    setResult(null);
    try {
      const report = await apiFetchBlob(`${path}?format=${format}`, { signal: request.signal });
      if (request.signal.aborted) return;
      const expectedType = format === "html" ? "text/html" : "application/json";
      if (!report.reportId || report.reportSchemaVersion !== "1" || report.reportTruncated === null || !report.contentType.toLowerCase().startsWith(expectedType)) {
        throw new Error("The server did not return a recognized evidence report. No file was downloaded.");
      }
      const url = URL.createObjectURL(report.blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = report.filename || `share-sentinel-${kind}-report.${format}`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      const releaseUrl = URL.revokeObjectURL.bind(URL);
      window.setTimeout(() => releaseUrl(url), 1000);
      setResult({ id: report.reportId, truncated: report.reportTruncated });
    } catch (caught) {
      if (!request.signal.aborted) setError(caught instanceof Error ? caught.message : "Report could not be downloaded.");
    } finally {
      if (controller.current === request) controller.current = null;
      if (!request.signal.aborted) setBusy(null);
    }
  }

  return <section aria-label={`${kind} evidence report`} className="evidence-report-download space-y-2">
    <h3 className="font-semibold">Evidence report</h3>
    <p className="text-sm">Download a bounded report of this {kind}, independent of the visible page and filters. Each download captures a new snapshot; report IDs and generation times may differ.</p>
    <p className="text-xs text-slate-500">{kind === "comparison" ? "Up to 200 resource changes and 1,000 item changes." : "Up to 100 occurrences and 100 activity entries."} Included rows, omissions, and evidence limitations are recorded in the report. HTML can be opened and printed or saved as PDF using the browser.</p>
    <div className="flex flex-wrap gap-2"><button className="inventory-button-secondary" disabled={busy !== null} onClick={() => void download("html")} type="button">{busy === "html" ? "Preparing HTML…" : "Download HTML (printable)"}</button><button className="inventory-button-secondary" disabled={busy !== null} onClick={() => void download("json")} type="button">{busy === "json" ? "Preparing JSON…" : "Download JSON"}</button></div>
    {error ? <StatusBanner tone="error" title="Evidence report unavailable"><p>{error} The investigation remains available; retry the download when access and service health permit.</p></StatusBanner> : null}
    {result ? <StatusBanner tone={result.truncated ? "warning" : "info"} title={result.truncated ? "Partial report download started" : "Report download started"}><p>Report ID: <code>{result.id}</code>. {result.truncated ? "The report contains an excerpt. Review each section’s omissions and continue the paginated investigation for additional evidence." : "Review the report’s evidence scope and limitations before sharing."}</p></StatusBanner> : null}
  </section>;
}
