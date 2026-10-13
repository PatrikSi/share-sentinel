import { DragEvent, useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { HonestProgress } from "@/components/honest-progress";
import { StatePanel } from "@/components/state-panel";
import { StatusBanner } from "@/components/status-banner";
import { apiFetch } from "@/lib/api";
import { ArtifactImport, ARTIFACT_SUFFIXES, formatFileSize, useArtifactImports } from "@/lib/use-artifact-imports";

type Project = { id: string; name: string };
type ProjectRoleStatus = "loading" | "ready" | "error";
const buttonClass = "rounded-lg border border-slate-300 px-3 py-2 text-xs font-semibold disabled:opacity-50 dark:border-slate-700";
const panelClass = "rounded-lg border border-slate-200 bg-white shadow-sm dark:border-slate-800 dark:bg-slate-950";
const fieldClass = "mt-2 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 dark:border-slate-700 dark:bg-slate-900";

function importStatus(entry: ArtifactImport): string {
  if (entry.state === "queued") return "Queued";
  if (entry.state === "checking") return "Checking run";
  if (entry.state === "creating") return "Creating run";
  if (entry.state === "uploading") return entry.transferred >= entry.size ? "Finalizing upload" : "Uploading";
  if (entry.state === "uploaded") return entry.queued === false ? "Waiting for worker" : "Uploaded";
  if (entry.state === "recorded") return "Already uploaded";
  if (entry.state === "cancelled") return "Cancelled";
  if (entry.state === "invalid") return "Not uploaded";
  return "Upload failed";
}

export function ProjectImportPage() {
  const { projectId } = useParams<{ projectId: string }>();
  const [project, setProject] = useState<Project | null>(null);
  const [projectRole, setProjectRole] = useState<string | null>(null);
  const [projectRoleStatus, setProjectRoleStatus] = useState<ProjectRoleStatus>(projectId ? "loading" : "error");
  const [projectRoleError, setProjectRoleError] = useState<string | null>(null);
  const [projectError, setProjectError] = useState<string | null>(null);
  const [projectContextNonce, setProjectContextNonce] = useState(0);
  const [runName, setRunName] = useState("");
  const [runDescription, setRunDescription] = useState("");
  const [dragActive, setDragActive] = useState(false);
  const dragDepth = useRef(0);
  const canImport = !!projectId && projectRoleStatus === "ready" && (projectRole === "operator" || projectRole === "admin");
  const { imports, busy, selectionNotice, addFiles, retry, cancel, remove, clearFinished } = useArtifactImports(projectId, canImport);

  useEffect(() => {
    setRunName("");
    setRunDescription("");
    setDragActive(false);
    dragDepth.current = 0;
  }, [projectId]);

  useEffect(() => {
    if (!projectId) return;
    const controller = new AbortController();
    setProject(null);
    setProjectRole(null);
    setProjectRoleStatus("loading");
    setProjectRoleError(null);
    setProjectError(null);
    apiFetch(`/projects/${projectId}`, { signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) setProject(data as Project); })
      .catch((error) => { if (!controller.signal.aborted) setProjectError(error instanceof Error ? error.message : "Project details could not be loaded."); });
    apiFetch(`/projects/${projectId}/my-role`, { signal: controller.signal })
      .then((data) => {
        if (controller.signal.aborted) return;
        setProjectRole((data?.role as string) || null);
        setProjectRoleStatus("ready");
      })
      .catch((error) => {
        if (controller.signal.aborted) return;
        setProjectRoleStatus("error");
        setProjectRoleError(error instanceof Error ? error.message : "Project access could not be confirmed.");
      });
    return () => controller.abort();
  }, [projectContextNonce, projectId]);

  const accepted = imports.filter((entry) => entry.state === "uploaded" || entry.state === "recorded").length;
  const needsAttention = imports.filter((entry) => ["failed", "cancelled", "invalid"].includes(entry.state)).length;
  const waiting = imports.filter((entry) => entry.state === "queued").length;
  const hasFinished = imports.some((entry) => !["queued", "checking", "creating", "uploading"].includes(entry.state));
  const dropZoneClass = !canImport
    ? "cursor-not-allowed border-slate-300 bg-slate-100 opacity-70 dark:border-slate-700 dark:bg-slate-900/60"
    : dragActive
      ? "cursor-pointer border-emerald-500 bg-emerald-50 dark:bg-emerald-900/20"
      : "cursor-pointer border-slate-300 bg-slate-50 hover:border-sky-400 hover:bg-sky-50 dark:border-slate-700 dark:bg-slate-900/40 dark:hover:bg-slate-900";

  function onDrop(event: DragEvent<HTMLLabelElement>) {
    event.preventDefault();
    dragDepth.current = 0;
    setDragActive(false);
    addFiles(Array.from(event.dataTransfer.files || []), runDescription, runName);
  }

  return (
    <section className="workspace">
      <div className="workspace-header">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-500">Run intake</p>
            <h1 className="mt-1 text-2xl font-semibold tracking-tight">Import scans</h1>
            <p className="mt-2 text-sm text-slate-600 dark:text-slate-300">{project ? project.name : projectId}</p>
            <p className="mt-2 text-sm text-slate-600 dark:text-slate-300">Drop or select files to start uploading. Each file creates its own run, with its filename as the default run name.</p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Link className={buttonClass} to="/projects" target={busy ? "_blank" : undefined} rel={busy ? "noopener noreferrer" : undefined}>Open Dashboard</Link>
            {projectId ? <Link className={buttonClass} to={`/projects/${projectId}/inventory`} target={busy ? "_blank" : undefined} rel={busy ? "noopener noreferrer" : undefined}>Project Inventory</Link> : null}
          </div>
        </div>
        {projectError ? <StatusBanner tone="error" title="Project details unavailable">{projectError}</StatusBanner> : null}
      </div>
      {!projectId ? (
        <div className="workspace-section"><StatePanel title="No Project Selected" description="Choose a project from the dashboard before importing a run." tone="warning" /></div>
      ) : (
        <div className="workspace-section space-y-4">
          <div className={`${panelClass} p-5`}>
            <details className="mb-4">
              <summary className="cursor-pointer text-sm font-semibold">Optional run details</summary>
              <div className="mt-3 grid gap-4 md:grid-cols-2">
                <label className="text-sm font-medium text-slate-700 dark:text-slate-300">
                  Run name (single file, optional)
                  <input aria-label="Run name (single file, optional)" aria-describedby="import-run-name-help" className={fieldClass} value={runName} maxLength={255} onChange={(event) => setRunName(event.target.value)} placeholder="Use the filename" />
                  <span className="mt-1 block text-xs text-slate-500" id="import-run-name-help">Applies when adding one file. Multiple files always use their individual filenames.</span>
                </label>
                <label className="text-sm font-medium text-slate-700 dark:text-slate-300">
                  Description
                  <textarea aria-label="Description" aria-describedby="import-description-help" className={`${fieldClass} min-h-[80px]`} value={runDescription} maxLength={4000} onChange={(event) => setRunDescription(event.target.value)} placeholder="Optional scope or collection notes; never paste secrets" />
                  <span className="mt-1 block text-xs text-slate-500" id="import-description-help">Applied to the files you add next.</span>
                </label>
              </div>
            </details>
            <label
              aria-disabled={!canImport}
              className={`flex min-h-[160px] flex-col items-center justify-center rounded-lg border-2 border-dashed px-6 py-6 text-center transition focus-within:ring-2 focus-within:ring-sky-500 ${dropZoneClass}`}
              onDragEnter={(event) => {
                event.preventDefault();
                if (canImport) { dragDepth.current += 1; setDragActive(true); }
              }}
              onDragLeave={(event) => {
                event.preventDefault();
                dragDepth.current = Math.max(0, dragDepth.current - 1);
                if (!dragDepth.current) setDragActive(false);
              }}
              onDragOver={(event) => {
                event.preventDefault();
                if (event.dataTransfer) event.dataTransfer.dropEffect = canImport ? "copy" : "none";
              }}
              onDrop={onDrop}
            >
              <input aria-label="Scan files" className="sr-only" disabled={!canImport} type="file" multiple accept={ARTIFACT_SUFFIXES.join(",")}
                onChange={(event) => {
                  addFiles(Array.from(event.currentTarget.files || []), runDescription, runName);
                  event.currentTarget.value = "";
                }} />
              <p className="text-lg font-semibold">{dragActive ? "Release to upload files" : busy ? "Drop more scan files or click to browse" : "Drop scan files here or click to browse"}</p>
              <p className="mt-2 text-sm text-slate-600 dark:text-slate-300">Select one or multiple files. Uploads start automatically, one file at a time.</p>
              <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">JSON, NDJSON, or JSONL, including .json.gz, .ndjson.gz, and .jsonl.gz.</p>
            </label>
            <p className="mt-3 text-xs text-slate-500 dark:text-slate-400">Use NDJSON or compressed NDJSON for large scans. Compact JSON is limited to 50 MiB.</p>
            {projectRoleStatus === "loading" ? <p className="mt-3 text-sm text-slate-500" role="status">Checking project access before enabling upload.</p> : null}
            {projectRoleStatus === "error" ? (
              <div className="mt-3 flex flex-wrap items-center gap-2 text-sm text-amber-700 dark:text-amber-300" role="alert">
                <span>Project access could not be confirmed. {projectRoleError} Upload remains disabled.</span>
                <button className={buttonClass} onClick={() => setProjectContextNonce((current) => current + 1)} type="button">Retry access check</button>
              </div>
            ) : null}
            {projectRoleStatus === "ready" && !canImport ? <p className="mt-3 text-sm text-amber-700 dark:text-amber-300">Operator or admin access is required for ingestion.</p> : null}
          </div>
          {selectionNotice ? <StatusBanner tone="info">{selectionNotice}</StatusBanner> : null}
          {imports.length > 0 ? (
            <div className={panelClass}>
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 p-4 dark:border-slate-800">
                <div>
                  <h2 className="text-lg font-semibold">Upload queue</h2>
                  <p className="mt-1 text-sm text-slate-600 dark:text-slate-300" aria-live="polite">{accepted} of {imports.length} uploaded{waiting ? ` · ${waiting} queued` : ""}{needsAttention ? ` · ${needsAttention} need attention` : ""}</p>
                </div>
                {hasFinished ? <button className={buttonClass} onClick={clearFinished} type="button">Clear finished</button> : null}
              </div>
              <div className="divide-y divide-slate-200 dark:divide-slate-800">
                {imports.map((entry) => {
                  const active = ["checking", "creating", "uploading"].includes(entry.state);
                  const uploaded = entry.state === "uploaded" || entry.state === "recorded";
                  const failed = ["failed", "cancelled", "invalid"].includes(entry.state);
                  const percent = entry.total > 0 ? Math.min(100, Math.round(entry.transferred / entry.total * 100)) : undefined;
                  return (
                    <article aria-label={entry.filename} className="p-4" key={entry.id}>
                      <div className="flex flex-wrap items-start justify-between gap-3">
                        <div className="min-w-0 flex-1">
                          <h3 className="break-all text-sm font-semibold">{entry.filename}</h3>
                          <p className="mt-1 text-xs text-slate-500">{formatFileSize(entry.size)}{entry.name !== entry.filename ? ` · Run: ${entry.name}` : ""}</p>
                        </div>
                        <p className={`text-sm font-semibold ${uploaded ? "text-emerald-700 dark:text-emerald-300" : failed ? "text-amber-700 dark:text-amber-300" : "text-slate-600 dark:text-slate-300"}`} aria-live="polite">{importStatus(entry)}</p>
                      </div>
                      {active || uploaded ? (
                        <div className="mt-3">
                          <HonestProgress label={`Upload progress for ${entry.filename}`} state={uploaded ? "complete" : "active"} toneClassName={uploaded ? "bg-emerald-500" : "bg-sky-500"} value={entry.state === "uploading" ? percent : undefined} />
                          {entry.state === "uploading" ? <p className="mt-1 text-xs text-slate-500">{formatFileSize(entry.transferred)} of {formatFileSize(entry.total)} transferred{percent != null ? ` (${percent}%)` : ""}</p> : null}
                        </div>
                      ) : null}
                      {uploaded ? <p className="mt-2 text-xs text-slate-500">{entry.runStatus === "FAILED" ? "The artifact was received, but ingest failed. Open the run to review diagnostics." : entry.queued === false ? "The artifact is stored. The worker will pick it up through recovery; open the run to follow ingest." : "The artifact is stored. Open the run to follow ingest and review results."}</p> : null}
                      {entry.error ? <p className="mt-2 text-sm text-rose-700 dark:text-rose-300" role="alert">{entry.error}</p> : null}
                      <div className="mt-3 flex flex-wrap gap-2">
                        {active ? <button className={buttonClass} onClick={() => cancel(entry.id)} type="button">Cancel upload</button> : null}
                        {entry.state === "failed" || entry.state === "cancelled" ? <button className={buttonClass} disabled={!canImport} onClick={() => retry(entry.id)} type="button">Retry upload</button> : null}
                        {entry.attempted ? <Link className={buttonClass} to={`/projects/${projectId}/runs/${entry.runId}`} target={busy ? "_blank" : undefined} rel={busy ? "noopener noreferrer" : undefined} title={busy ? "Open run in a new tab while uploads continue" : undefined}>View run</Link> : null}
                        {!active && !uploaded ? <button className={buttonClass} onClick={() => remove(entry.id)} type="button">Remove</button> : null}
                      </div>
                    </article>
                  );
                })}
              </div>
              <p className="border-t border-slate-200 p-4 text-xs text-slate-500 dark:border-slate-800">Uploads and ingest run separately. Stay on this page while files transfer; links open in a new tab while uploads are active.</p>
            </div>
          ) : null}
          <details className="text-xs text-slate-500 dark:text-slate-400">
            <summary className="cursor-pointer font-semibold">About collection artifacts</summary>
            <p className="mt-2">Collection credentials stay on the collector host. SharePoint artifacts contain metadata and collection context; document content is not downloaded.</p>
          </details>
        </div>
      )}
    </section>
  );
}
