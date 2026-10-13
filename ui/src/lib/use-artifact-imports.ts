import { useEffect, useRef, useState } from "react";

import { ApiError, apiFetch, apiUploadArtifact } from "@/lib/api";

export const ARTIFACT_SUFFIXES = [".ndjson.gz", ".jsonl.gz", ".json.gz", ".ndjson", ".jsonl", ".json"] as const;

type ImportState = "queued" | "checking" | "creating" | "uploading" | "uploaded" | "recorded" | "failed" | "cancelled" | "invalid";

export type ArtifactImport = {
  id: string;
  file: File | null;
  filename: string;
  size: number;
  name: string;
  description: string | null;
  state: ImportState;
  attempted: boolean;
  runId: string;
  transferred: number;
  total: number;
  queued: boolean | null;
  runStatus: string | null;
  error: string | null;
};

type RunReference = {
  id: string;
  status: string;
  artifact_size?: number | null;
  artifact_sha256?: string | null;
  artifact_content_type?: string | null;
};

export function artifactSuffix(filename: string) {
  return ARTIFACT_SUFFIXES.find((suffix) => filename.toLowerCase().endsWith(suffix)) || null;
}

export function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)} GB`;
}

function validationError(file: File, name: string): string | null {
  if (file.size <= 0) return "This file is empty. Choose a non-empty scan artifact.";
  if (!artifactSuffix(file.name)) return "Unsupported file format. Use .json, .ndjson, or .jsonl, optionally ending in .gz. Bare .gz files need a format suffix, such as .ndjson.gz.";
  if (!name.trim() || Array.from(name).length > 255) return "Run names must contain 1–255 characters. Rename the file or set an optional name for a single-file import.";
  return null;
}

function hasArtifact(run: RunReference): boolean {
  return run.artifact_size != null || !!run.artifact_sha256 || !!run.artifact_content_type || ["UPLOADED", "INGESTING", "COMPLETE"].includes(run.status);
}

export function useArtifactImports(projectId: string | undefined, canImport: boolean) {
  const [imports, setImports] = useState<ArtifactImport[]>([]);
  const [selectionNotice, setSelectionNotice] = useState<string | null>(null);
  const importsRef = useRef<ArtifactImport[]>([]);
  const generationRef = useRef(0);
  const projectRef = useRef(projectId);
  const accessRef = useRef(canImport);
  const activeRef = useRef<{ id: string; controller: AbortController } | null>(null);
  projectRef.current = projectId;
  accessRef.current = canImport;

  function publish(next: ArtifactImport[]) {
    importsRef.current = next;
    setImports(next);
  }

  function update(id: string, patch: Partial<ArtifactImport>) {
    publish(importsRef.current.map((entry) => entry.id === id ? { ...entry, ...patch } : entry));
  }

  useEffect(() => {
    importsRef.current = [];
    setImports([]);
    setSelectionNotice(null);
    return () => {
      generationRef.current += 1;
      activeRef.current?.controller.abort();
      activeRef.current = null;
    };
  }, [projectId]);

  const busy = imports.some((entry) => ["queued", "checking", "creating", "uploading"].includes(entry.state));
  useEffect(() => {
    if (!busy) return;
    const warnBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warnBeforeUnload);
    return () => window.removeEventListener("beforeunload", warnBeforeUnload);
  }, [busy]);

  useEffect(() => {
    if (canImport) void startNext();
  }, [canImport, projectId]);

  async function startNext() {
    const targetProjectId = projectRef.current;
    if (activeRef.current || !targetProjectId || !accessRef.current) return;
    const nextEntry = importsRef.current.find((candidate) => candidate.state === "queued");
    if (!nextEntry?.file) return;
    const entry = nextEntry;
    const file = nextEntry.file;
    const generation = generationRef.current;
    const operation = { id: entry.id, controller: new AbortController() };
    activeRef.current = operation;
    const signal = operation.controller.signal;
    const current = () => generationRef.current === generation && projectRef.current === targetProjectId && activeRef.current === operation;
    const runPath = () => `/projects/${targetProjectId}/runs/${entry.runId}`;

    function recordExisting(run: RunReference) {
      update(entry.id, { state: "recorded", runStatus: run.status, error: null, file: null });
    }

    async function checkRun(): Promise<RunReference | null> {
      try {
        return await apiFetch(runPath(), { signal }) as RunReference;
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) return null;
        throw error;
      }
    }

    try {
      let run: RunReference | null = null;
      if (entry.attempted) {
        update(entry.id, { state: "checking", error: null });
        run = await checkRun();
        if (!current()) return;
        if (signal.aborted) throw new DOMException("Upload cancelled.", "AbortError");
        if (run && hasArtifact(run)) {
          recordExisting(run);
          return;
        }
        if (run && !["PENDING_UPLOAD", "FAILED"].includes(run.status)) throw new Error("This run cannot accept an upload. Open the run to inspect its current state.");
      }
      if (!run) {
        update(entry.id, { state: "creating", attempted: true, error: null });
        try {
          run = await apiFetch(`/projects/${targetProjectId}/runs`, {
            method: "POST", signal,
            body: JSON.stringify({ run_id: entry.runId, name: entry.name, description: entry.description }),
          }) as RunReference;
        } catch (error) {
          if (!(error instanceof ApiError && error.status === 409)) throw error;
          run = await checkRun();
          if (!run) throw new Error("Run creation is still unresolved. Retry to check the same run again.");
        }
        if (!current()) return;
        if (signal.aborted) throw new DOMException("Upload cancelled.", "AbortError");
        if (run.id !== entry.runId) throw new Error("The server returned a different run ID. Inspect the run before continuing.");
        if (hasArtifact(run)) {
          recordExisting(run);
          return;
        }
      }
      if (signal.aborted) throw new DOMException("Upload cancelled.", "AbortError");
      update(entry.id, { state: "uploading", error: null, transferred: 0, total: file.size });
      const suffix = artifactSuffix(file.name)!;
      const result = await apiUploadArtifact(`${runPath()}/artifact`, file, {
        filename: `artifact${suffix}`,
        contentType: suffix.endsWith(".gz") ? "application/gzip" : suffix === ".json" ? "application/json" : "application/x-ndjson",
        createOnly: true,
        signal,
        onProgress: (loaded, total) => {
          if (current() && !signal.aborted) update(entry.id, { transferred: loaded, total: total || file.size });
        },
      }) as { queued?: boolean } | null;
      if (!current()) return;
      if (signal.aborted) throw new DOMException("Upload cancelled.", "AbortError");
      update(entry.id, { state: "uploaded", transferred: file.size, queued: result?.queued ?? null, error: null, file: null });
    } catch (error) {
      if (!current()) return;
      // A competing attempt may have committed after our initial status check.
      // The create-only upload condition keeps that artifact immutable.
      if (!signal.aborted && error instanceof ApiError && [409, 412].includes(error.status)) {
        try {
          const run = await checkRun();
          if (!current()) return;
          if (run && hasArtifact(run)) {
            recordExisting(run);
            return;
          }
        } catch {
          // Keep the original failure and its run link available for recovery.
        }
      }
      if (!current()) return;
      const cancelled = signal.aborted || (error instanceof DOMException && error.name === "AbortError");
      update(entry.id, {
        state: cancelled ? "cancelled" : "failed",
        error: cancelled ? "Upload cancelled. Retry checks this run before continuing." : `${error instanceof Error ? error.message : "Import failed."} Retry checks this run before continuing.`,
      });
    } finally {
      if (current()) {
        activeRef.current = null;
        void startNext();
      }
    }
  }

  function addFiles(files: File[], description: string, singleFileName = "") {
    if (!projectRef.current || !accessRef.current) return;
    let duplicates = 0;
    const next = [...importsRef.current];
    for (const file of files) {
      if (next.some((entry) => entry.file === file)) {
        duplicates += 1;
        continue;
      }
      const name = files.length === 1 && singleFileName.trim() ? singleFileName.trim() : file.name;
      const error = validationError(file, name);
      const id = crypto.randomUUID();
      next.push({ id, runId: id, file, filename: file.name, size: file.size, name,
        description: description.trim() || null, state: error ? "invalid" : "queued", attempted: false,
        transferred: 0, total: file.size, queued: null, runStatus: null, error });
    }
    publish(next);
    setSelectionNotice(duplicates ? `${duplicates} ${duplicates === 1 ? "file is" : "files are"} already in the upload list. Retry the existing entry, or clear finished entries before importing it again.` : null);
    void startNext();
  }

  function retry(id: string) {
    if (!accessRef.current) return;
    const entry = importsRef.current.find((candidate) => candidate.id === id);
    if (!entry || !["failed", "cancelled"].includes(entry.state) || !entry.file) return;
    update(id, { state: "queued", error: null });
    void startNext();
  }

  function cancel(id: string) {
    if (activeRef.current?.id === id) activeRef.current.controller.abort();
  }

  function remove(id: string) {
    if (activeRef.current?.id === id) return;
    publish(importsRef.current.filter((entry) => entry.id !== id));
    setSelectionNotice(null);
  }

  function clearFinished() {
    publish(importsRef.current.filter((entry) => ["queued", "checking", "creating", "uploading"].includes(entry.state)));
    setSelectionNotice(null);
  }

  return { imports, busy, selectionNotice, addFiles, retry, cancel, remove, clearFinished };
}
