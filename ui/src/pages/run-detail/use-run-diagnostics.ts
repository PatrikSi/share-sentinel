import { useState } from "react";

import { useSession, useSessionGeneration } from "@/lib/auth";
import { runDiagnosticCounts, type DiagnosticCategory } from "@/lib/run-diagnostics";
import type { RunInfo, RunIssue, RunIssueSeverity } from "./types";
import {
  runCursorNotice,
  useRunCollection,
  useRunCursor,
  useRunDebouncedValue,
  useRunScopedState,
} from "./use-run-collection";

export function useRunDiagnostics({
  projectId,
  runId,
  run,
  activeTab,
  reloadNonce,
  initialCategory,
  onAccessDenied,
}: {
  projectId?: string;
  runId?: string;
  run: RunInfo | null;
  activeTab: string;
  reloadNonce: number;
  initialCategory: DiagnosticCategory;
  onAccessDenied?: (error: unknown) => void;
}) {
  const session = useSession(),
    generation = useSessionGeneration();
  const sessionReady =
    session.status === "authenticated" &&
    session.user?.is_active === true &&
    session.user?.is_approved === true;
  const scope = JSON.stringify([session.status, session.user?.id, generation, projectId, runId]);
  const [filters, update] = useRunScopedState<{
    issueSearch: string;
    issueSeverity: RunIssueSeverity;
    issueCategory: DiagnosticCategory;
  }>(scope, { issueSearch: "", issueSeverity: "all", issueCategory: initialCategory });
  const search = useRunDebouncedValue(filters.issueSearch, 300, scope);
  const active = activeTab === "issues";
  const { issues: issueCount, connections: connectionCount } = runDiagnosticCounts(run?.summary);
  const pager = useRunCursor(
    JSON.stringify([scope, filters.issueSearch, filters.issueSeverity, filters.issueCategory]),
  );
  const [retryNonce, setRetryNonce] = useState(0);
  const admissionScope = JSON.stringify([scope, reloadNonce, retryNonce]);
  const readScope = JSON.stringify([admissionScope, run?.status, issueCount, connectionCount]);
  const [withdrawn, setWithdrawn] = useState<{ scope: string; message: string } | null>(null);
  const accessError = withdrawn?.scope === admissionScope ? withdrawn.message : null;
  const admitted =
    !!projectId &&
    !!runId &&
    run?.id.toLowerCase() === runId.toLowerCase() &&
    sessionReady &&
    !accessError;
  const query = new URLSearchParams({ limit: "50", category: active ? filters.issueCategory : "issue" });
  if (active) {
    if (search.trim()) query.set("search", search.trim());
    if (filters.issueSeverity !== "all") query.set("severity", filters.issueSeverity);
    if (pager.cursor) query.set("cursor", pager.cursor);
  }
  const collection = useRunCollection<RunIssue>({
    maxRows: 50,
    scope: JSON.stringify([readScope, active]),
    path: `/projects/${encodeURIComponent(projectId || "")}/runs/${encodeURIComponent(runId || "")}/errors?${query}`,
    enabled: admitted && (active || issueCount > 0) && (!active || search === filters.issueSearch),
    reloadNonce,
    fallback: "Run diagnostics could not be loaded.",
    onDenied: (error) => {
      setWithdrawn({
        scope: admissionScope,
        message:
          error instanceof Error
            ? error.message
            : "Current access to these run diagnostics could not be confirmed.",
      });
      onAccessDenied?.(error);
    },
  });
  const [selection, setSelection] = useState<{ key: string; id: number } | null>(null);
  const selectedIssueId =
    selection?.key === readScope && collection.rows.some((row) => row.id === selection.id)
      ? selection.id
      : collection.rows[0]?.id || null;
  const changeDiagnosticCategory = (issueCategory: DiagnosticCategory) => {
    pager.reset();
    setSelection(null);
    update({ issueCategory, issueSeverity: "all" });
  };
  return {
    ...filters,
    setIssueSearch: (issueSearch: string) => {
      setSelection(null);
      update({ issueSearch });
    },
    setIssueSeverity: (issueSeverity: RunIssueSeverity) => {
      setSelection(null);
      update({ issueSeverity });
    },
    changeDiagnosticCategory,
    openDiagnostics: (issueCategory: DiagnosticCategory) => {
      pager.reset();
      setSelection(null);
      update({ issueCategory, issueSeverity: "all", issueSearch: "" });
    },
    issues: collection.rows,
    issuesBusy: collection.busy || (admitted && active && search !== filters.issueSearch),
    issuesError: accessError || collection.error,
    selectedIssueId,
    selectedIssue: collection.rows.find((row) => row.id === selectedIssueId) || null,
    setSelectedIssueId: (id: number) => setSelection({ key: readScope, id }),
    issuePreview: collection.rows.filter((row) => row.category !== "connection_observation").slice(0, 3),
    issueCount,
    connectionCount,
    diagnosticCount:
      filters.issueCategory === "issue"
        ? issueCount
        : filters.issueCategory === "connection_observation"
          ? connectionCount
          : issueCount + connectionCount,
    issuePage: pager.history.length + 1,
    firstIssue: pager.reset,
    issueNotice: runCursorNotice(collection.next, pager),
    canPreviousIssue: !!pager.history.length,
    canNextIssue:
      !!collection.next &&
      collection.next !== pager.cursor &&
      !pager.history.includes(collection.next) &&
      pager.history.length < 99,
    nextIssue: () => {
      if (!collection.busy) {
        setSelection(null);
        pager.next(collection.next);
      }
    },
    previousIssue: () => {
      setSelection(null);
      pager.previous();
    },
    retry: () => setRetryNonce((current) => current + 1),
  };
}

export type RunDiagnosticsController = ReturnType<typeof useRunDiagnostics>;
