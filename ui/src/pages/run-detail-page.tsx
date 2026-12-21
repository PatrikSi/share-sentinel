import { type KeyboardEvent as ReactKeyboardEvent, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { AccessEvidencePanel } from "@/components/access-evidence-panel";
import { RunActivityPanel } from "@/components/run-activity-panel";
import { HonestProgress } from "@/components/honest-progress";
import { CollectionContextPanel, ProviderBadge } from "@/components/provider-context";
import { StatePanel } from "@/components/state-panel";
import { StatusBanner } from "@/components/status-banner";
import { apiFetch } from "@/lib/api";
import { useSettledPolling } from "@/lib/use-settled-polling";
import { useSession, useSessionGeneration } from "@/lib/auth";
import { copyText } from "@/lib/clipboard";
import { canCreateMaterializedComparison } from "@/lib/comparisons";
import { CONNECTION_OBSERVATION_DESCRIPTION, diagnosticCategory, runDiagnosticCounts, type DiagnosticCategory } from "@/lib/run-diagnostics";
import {
  collectionContextProvider,
  compareCollectionContexts,
} from "@/lib/provider-context";

import { RunDiagnosticsPanel } from "./run-detail/diagnostics-panel";
import { RunExplorePanel } from "./run-detail/explore-panel";
import { RunSearchPanel } from "./run-detail/search-panel";
import { formatBytes, issueSeverityLabel, issueSeverityTone } from "./run-detail/presentation";
import type { ProjectRoleStatus, RunCompareOption, RunDetailTab, RunDiffResult, RunInfo, RunIssue, RunProgress } from "./run-detail/types";
import { useRunBrowser } from "./run-detail/use-run-browser";
import { useRunDiagnostics } from "./run-detail/use-run-diagnostics";
import { privateReadDenied } from "./run-detail/use-run-collection";

const RUN_DETAIL_TABS: RunDetailTab[] = ["overview", "issues", "diff", "explore", "search"];

const RUN_STATUS_COLORS: Record<string, string> = {
  PENDING_UPLOAD: "bg-slate-200 text-slate-900 dark:bg-slate-800 dark:text-slate-200",
  UPLOADED: "bg-amber-200 text-amber-900 dark:bg-amber-900/40 dark:text-amber-200",
  INGESTING: "bg-sky-200 text-sky-900 dark:bg-sky-900/40 dark:text-sky-200",
  COMPLETE: "bg-emerald-200 text-emerald-900 dark:bg-emerald-900/40 dark:text-emerald-200",
  FAILED: "bg-rose-200 text-rose-900 dark:bg-rose-900/40 dark:text-rose-200",
};

const RUN_DETAIL_TAB_COPY: Record<RunDetailTab, { label: string; description: string }> = {
  overview: {
    label: "Overview",
    description: "Status, baseline context, and next actions for this collector run.",
  },
  issues: {
    label: "Diagnostics",
    description: "Review collection issues and connection observations with source, resource, and path context.",
  },
  diff: {
    label: "Diff",
    description: "Compare this run to the chosen baseline and review churn.",
  },
  explore: {
    label: "Explore",
    description: "Browse sites or endpoints, their resources, and collected items inside this run.",
  },
  search: {
    label: "Search",
    description: "Run-scoped item search with reusable saved queries.",
  },
};

function readInitialRunDetailTab(search: URLSearchParams): RunDetailTab {
  const candidate = search.get("view");
  return RUN_DETAIL_TABS.includes(candidate as RunDetailTab) ? (candidate as RunDetailTab) : "overview";
}

function readInitialEvidenceResource(): number | null {
  if (typeof window === "undefined") return null;
  const value = Number(new URLSearchParams(window.location.search).get("evidenceResource"));
  return Number.isSafeInteger(value) && value > 0 ? value : null;
}

function readInitialBaselineRun(): string {
  if (typeof window === "undefined") return "";
  return new URLSearchParams(window.location.search).get("baselineRun")?.trim() || "";
}

function parseLineOffset(progress: RunProgress | null | undefined): number {
  const raw = progress?.line_offset;
  const parsed = typeof raw === "number" ? raw : Number.parseInt(String(raw ?? "0"), 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 0;
}

function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}

function describeRunStatus(run: RunInfo | null) {
  if (!run) {
    return {
      headline: "Loading run status",
      detail: "Fetching current queue state, ingest checkpoint, and summary counters.",
      progressTone: "bg-slate-400",
      progressState: "active" as const,
      metaLabel: "Checkpoint",
      metaValue: "Waiting for run metadata",
      lastError: null as string | null,
    };
  }

  const lineOffset = parseLineOffset(run.ingest_progress);
  const { issues: issueCount, connections: connectionCount } = runDiagnosticCounts(run.summary);
  const lastError = typeof run.ingest_progress?.last_error === "string" ? run.ingest_progress.last_error : null;
  const attemptCount = Math.max(0, Number(run.ingest_progress?.attempt_count || 0));
  const nextRetryAt = typeof run.ingest_progress?.next_retry_at === "string" ? run.ingest_progress.next_retry_at : null;
  const parsedRetryAt = nextRetryAt ? new Date(nextRetryAt) : null;
  const retryAtLabel = parsedRetryAt && !Number.isNaN(parsedRetryAt.getTime()) ? parsedRetryAt.toLocaleString() : null;

  if (run.status === "PENDING_UPLOAD") {
    return {
      headline: "Waiting for artifact upload",
      detail: "The run record exists, but no artifact has been attached yet.",
      progressTone: "bg-slate-400",
      progressState: "idle" as const,
      metaLabel: "Artifact",
      metaValue: "Upload not started",
      lastError,
    };
  }

  if (run.status === "UPLOADED") {
    if (attemptCount > 0 || nextRetryAt || lastError) {
      return {
        headline: "Ingest retry scheduled",
        detail: `${lastError || "The previous ingest attempt did not complete."} ${retryAtLabel ? `The next attempt is scheduled for ${retryAtLabel}.` : "The worker will retry when the recovery schedule permits."}`,
        progressTone: "bg-amber-500",
        progressState: "active" as const,
        metaLabel: "Retry",
        metaValue: `Attempt ${attemptCount + 1}${retryAtLabel ? ` · ${retryAtLabel}` : " pending"}`,
        lastError,
      };
    }
    return {
      headline: "Artifact queued for worker pickup",
      detail: "Upload finished. The worker has not started parsing the artifact yet.",
      progressTone: "bg-amber-500",
      progressState: "active" as const,
      metaLabel: "Checkpoint",
      metaValue: lineOffset > 0 ? `Line ${lineOffset.toLocaleString()}` : "Waiting for first checkpoint",
      lastError,
    };
  }

  if (run.status === "INGESTING") {
    return {
      headline: "Worker is ingesting collector output",
      detail:
        lineOffset > 0
          ? `The worker has confirmed progress through line ${lineOffset.toLocaleString()}. Counts below update as records are committed.`
          : "The worker has started, but no progress checkpoint has been written yet.",
      progressTone: "bg-sky-500",
      progressState: "active" as const,
      metaLabel: "Checkpoint",
      metaValue: lineOffset > 0 ? `Line ${lineOffset.toLocaleString()}` : "Starting parse",
      lastError,
    };
  }

  if (run.status === "FAILED") {
    return {
      headline: "Ingest failed before completion",
      detail: lastError || "The worker reported a failure. Review the collection issues and the last checkpoint below.",
      progressTone: "bg-rose-500",
      progressState: "failed" as const,
      metaLabel: "Last checkpoint",
      metaValue: lineOffset > 0 ? `Line ${lineOffset.toLocaleString()}` : "No checkpoint recorded",
      lastError,
    };
  }

  if (issueCount > 0) {
    return {
      headline: "Ingest completed with collection issues",
      detail: `The ingest finished, but ${issueCount.toLocaleString()} warning or error record${issueCount === 1 ? "" : "s"} ${issueCount === 1 ? "was" : "were"} stored for operator review.`,
      progressTone: "bg-amber-500",
      progressState: "complete" as const,
      metaLabel: "Checkpoint",
      metaValue: lineOffset > 0 ? `Line ${lineOffset.toLocaleString()}` : "Completed",
      lastError,
    };
  }

  if (connectionCount > 0) {
    const noInventory = run.summary?.endpoints === 0 && run.summary?.resources === 0 && run.summary?.items === 0;
    return {
      headline: noInventory ? "Ingest completed · no inventory collected" : "Ingest completed",
      detail: `${connectionCount.toLocaleString()} connection observation${connectionCount === 1 ? " was" : "s were"} recorded. Review the connection details for coverage limitations and possible sign-in timeouts.`,
      progressTone: "bg-slate-400",
      progressState: "complete" as const,
      metaLabel: "Checkpoint",
      metaValue: lineOffset > 0 ? `Line ${lineOffset.toLocaleString()}` : "Completed",
      lastError,
    };
  }

  return {
    headline: "Ingest completed",
    detail: "The worker finished parsing the artifact and no collection issues were recorded.",
    progressTone: "bg-emerald-500",
    progressState: "complete" as const,
    metaLabel: "Checkpoint",
    metaValue: lineOffset > 0 ? `Line ${lineOffset.toLocaleString()}` : "Completed",
    lastError,
  };
}

export function RunDetailPage() {
  const { projectId, runId } = useParams<{ projectId: string; runId: string }>();
  const [searchParams, setSearchParams] = useSearchParams();
  const navigate = useNavigate();
  const session = useSession();
  const generation = useSessionGeneration();
  const sessionReady = session.status === "authenticated" && session.user?.is_active === true && session.user?.is_approved === true;
  const runRouteKey = JSON.stringify([session.status, session.user?.id, generation, projectId, runId]);
  const currentRoute = useRef<string | null>(runRouteKey);
  currentRoute.current = runRouteKey;
  const readBoundary = useRef({ route: runRouteKey, epoch: 0, denied: false });
  if (readBoundary.current.route !== runRouteKey) readBoundary.current = { route: runRouteKey, epoch: readBoundary.current.epoch + 1, denied: false };
  const [, updateReadAdmission] = useState(0);
  const privateReadsDenied = readBoundary.current.denied;
  const readIsCurrent = (signal: AbortSignal, epoch: number) => !signal.aborted && currentRoute.current === runRouteKey && readBoundary.current.route === runRouteKey && readBoundary.current.epoch === epoch && !readBoundary.current.denied;
  const comparisonFlight = useRef(false);
  const [run, setRun] = useState<RunInfo | null>(null);
  const [runScope, setRunScope] = useState<string | null>(null);
  const [runLoading, setRunLoading] = useState(true);
  const [projectRuns, setProjectRuns] = useState<RunCompareOption[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [errorRunRouteKey, setErrorRunRouteKey] = useState<string | null>(null);
  const [refreshWarning, setRefreshWarning] = useState<string | null>(null);
  const [baselineOptionsError, setBaselineOptionsError] = useState<string | null>(null);
  const [diffError, setDiffError] = useState<string | null>(null);
  const [diffReferenceUnavailable, setDiffReferenceUnavailable] = useState(false);
  const [diffLoading, setDiffLoading] = useState(false);
  const [selectedBaselineRunId, setSelectedBaselineRunId] = useState(readInitialBaselineRun);
  const [runDiff, setRunDiff] = useState<RunDiffResult | null>(null);
  const [activeTab, setActiveTab] = useState<RunDetailTab>(() => readInitialRunDetailTab(searchParams));
  const [selectedEvidenceResource, setSelectedEvidenceResource] = useState<number | null>(readInitialEvidenceResource);
  const [creatingComparison, setCreatingComparison] = useState(false);
  const [comparisonCreateError, setComparisonCreateError] = useState<string | null>(null);
  const [comparisonOutcomeUnknown, setComparisonOutcomeUnknown] = useState(false);
  const [projectRole, setProjectRole] = useState<string | null>(null);
  const [projectRoleStatus, setProjectRoleStatus] = useState<ProjectRoleStatus>("idle");
  const [projectRoleReloadNonce, setProjectRoleReloadNonce] = useState(0);

  const [artifactCopyStatus, setArtifactCopyStatus] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);

  function withdrawRunAccess(caught: unknown) {
    if (currentRoute.current !== runRouteKey || readBoundary.current.route !== runRouteKey || readBoundary.current.denied) return;
    readBoundary.current = { route: runRouteKey, epoch: readBoundary.current.epoch + 1, denied: true };
    updateReadAdmission((value) => value + 1);
    setProjectRuns([]);
    setProjectRole(null);
    setProjectRoleStatus("error");
    setRunDiff(null);
    setDiffLoading(false);
    setDiffError(null);
    setDiffReferenceUnavailable(false);
    setBaselineOptionsError(null);
    setRefreshWarning(null);
    setRun(null);
    setRunScope(null);
    setRunLoading(false);
    setErrorRunRouteKey(runRouteKey);
    setError(caught instanceof Error ? caught.message : "Current access to this run could not be confirmed. Retry to make a fresh request.");
    setSelectedEvidenceResource(null);
  }
  const availableRun = runScope === runRouteKey && sessionReady && !privateReadsDenied && run?.id.toLowerCase() === runId?.toLowerCase() ? run : null;
  const browser = useRunBrowser({ projectId, runId, activeTab, reloadNonce, available: !!availableRun, onAccessDenied: withdrawRunAccess });
  const diagnostics = useRunDiagnostics({ projectId, runId, run: availableRun, activeTab, reloadNonce, initialCategory: diagnosticCategory(searchParams.get("category")), onAccessDenied: withdrawRunAccess });
  const { issueCategory, issuesError, issuesBusy, issuePreview, issueCount, connectionCount, setSelectedIssueId } = diagnostics;

  useEffect(() => {
    currentRoute.current = runRouteKey;
    return () => { currentRoute.current = null; };
  }, [runRouteKey]);

  useEffect(() => {
    setSearchParams((current) => {
      const next = new URLSearchParams(current);
      if (activeTab === "overview") next.delete("view");
      else next.set("view", activeTab);
      if (issueCategory === "issue") next.delete("category");
      else next.set("category", issueCategory);
      if (selectedEvidenceResource) next.set("evidenceResource", String(selectedEvidenceResource));
      else next.delete("evidenceResource");
      if (selectedBaselineRunId) next.set("baselineRun", selectedBaselineRunId);
      else next.delete("baselineRun");
      return next;
    }, { replace: true });
  }, [activeTab, issueCategory, selectedBaselineRunId, selectedEvidenceResource, setSearchParams]);

  useEffect(() => {
    if (privateReadsDenied) return;
    if (!projectId || !runId || !sessionReady) {
      setRun(null);
      setRunLoading(false);
      setErrorRunRouteKey(runRouteKey);
      setError(!projectId || !runId ? "The project or run identifier is missing from this route." : "This session cannot load project runs until the account is active and approved.");
      return;
    }
    const controller = new AbortController();
    const requestEpoch = readBoundary.current.epoch;
    setRun(null);
    setRunLoading(true);
    setErrorRunRouteKey(null);
    setError(null);
    apiFetch(`/projects/${projectId}/runs/${runId}`, { signal: controller.signal })
      .then((data) => {
        if (!readIsCurrent(controller.signal, requestEpoch)) return;
        const fetchedRun = data as RunInfo | null;
        if (!fetchedRun || fetchedRun.id.toLowerCase() !== runId.toLowerCase()) {
          setErrorRunRouteKey(runRouteKey);
          setError("The run response did not match the run requested by this route.");
          return;
        }
        setRun(fetchedRun);
        setRunScope(runRouteKey);
      })
      .catch((err) => {
        if (readIsCurrent(controller.signal, requestEpoch) && !isAbortError(err)) {
          if (privateReadDenied(err)) { withdrawRunAccess(err); return; }
          setErrorRunRouteKey(runRouteKey);
          setError(err instanceof Error ? err.message : "Run details could not be loaded.");
        }
      })
      .finally(() => {
        if (readIsCurrent(controller.signal, requestEpoch)) setRunLoading(false);
      });
    return () => controller.abort();
  }, [projectId, reloadNonce, runId, runRouteKey, privateReadsDenied]);

  useEffect(() => {
    if (!projectId || !sessionReady || privateReadsDenied || activeTab !== "diff") return;
    const controller = new AbortController();
    const requestEpoch = readBoundary.current.epoch;
    setProjectRuns([]);
    setBaselineOptionsError(null);
    apiFetch(`/projects/${projectId}/runs?limit=200`, { signal: controller.signal })
      .then((data) => {
        if (readIsCurrent(controller.signal, requestEpoch)) setProjectRuns((data?.items || []) as RunCompareOption[]);
      })
      .catch((err) => {
        if (readIsCurrent(controller.signal, requestEpoch) && !isAbortError(err)) {
          if (privateReadDenied(err)) { withdrawRunAccess(err); return; }
          setBaselineOptionsError(
            err instanceof Error ? err.message : "Recent baseline run choices could not be loaded.",
          );
        }
      });
    return () => controller.abort();
  }, [activeTab, projectId, reloadNonce, runRouteKey, privateReadsDenied]);

  useEffect(() => {
    if (!projectId || !sessionReady || privateReadsDenied || activeTab !== "diff") {
      setProjectRole(null);
      setProjectRoleStatus("idle");
      return;
    }
    const controller = new AbortController();
    const requestEpoch = readBoundary.current.epoch;
    setProjectRole(null);
    setProjectRoleStatus("loading");
    apiFetch(`/projects/${encodeURIComponent(projectId)}/my-role`, { signal: controller.signal })
      .then((data) => {
        if (!readIsCurrent(controller.signal, requestEpoch)) return;
        setProjectRole(typeof data?.role === "string" ? data.role.toLowerCase() : null);
        setProjectRoleStatus("ready");
      })
      .catch((caught) => {
        if (!readIsCurrent(controller.signal, requestEpoch) || isAbortError(caught)) return;
        if (privateReadDenied(caught)) { withdrawRunAccess(caught); return; }
        setProjectRole(null);
        setProjectRoleStatus("error");
      });
    return () => controller.abort();
  }, [activeTab, projectId, projectRoleReloadNonce, reloadNonce, runRouteKey, privateReadsDenied]);

  const baselineOptions = useMemo(() => {
    if (!runId) return [];
    const currentCreatedAt = run ? new Date(run.created_at).getTime() : Number.POSITIVE_INFINITY;
    return projectRuns.filter((candidate) => {
      if (candidate.id === runId || candidate.status !== "COMPLETE") return false;
      const createdAt = new Date(candidate.created_at).getTime();
      return Number.isFinite(createdAt) ? createdAt <= currentCreatedAt : true;
    });
  }, [projectRuns, run, runId]);

  useEffect(() => {
    setSelectedBaselineRunId(readInitialBaselineRun());
    setRunDiff(null);
    setDiffError(null);
    setDiffReferenceUnavailable(false);
    setArtifactCopyStatus(null);
    setSelectedEvidenceResource(readInitialEvidenceResource());
    setComparisonCreateError(null);
    setComparisonOutcomeUnknown(false);
    setActiveTab(readInitialRunDetailTab(searchParams));
  }, [projectId, runId, runRouteKey]);

  useEffect(() => {
    if (!projectId || !runId || !availableRun || !run || privateReadsDenied) return;
    if (activeTab !== "diff") return;
    if (run.status !== "COMPLETE") {
      setDiffLoading(false);
      setDiffError(null);
      setRunDiff(null);
      return;
    }
    const controller = new AbortController();
    const requestEpoch = readBoundary.current.epoch;
    setDiffLoading(true);
    setDiffError(null);
    setRunDiff(null);
    const query = new URLSearchParams();
    if (selectedBaselineRunId) query.set("baseline_run_id", selectedBaselineRunId);
    const suffix = query.toString() ? `?${query.toString()}` : "";

    apiFetch(`/projects/${projectId}/runs/${runId}/diff${suffix}`, { signal: controller.signal })
      .then((data) => {
        if (!readIsCurrent(controller.signal, requestEpoch)) return;
        const payload = data as RunDiffResult;
        setRunDiff(payload);
        setDiffReferenceUnavailable(false);
        if (!selectedBaselineRunId && payload.baseline_run?.id) {
          setSelectedBaselineRunId(payload.baseline_run.id);
        }
      })
      .catch(async (err) => {
        if (readIsCurrent(controller.signal, requestEpoch) && !isAbortError(err)) {
          const missingReference = err && typeof err === "object" && "status" in err && err.status === 404;
          // Both current/baseline lookups share404. Reconfirm this run before
          // retaining its facts and allowing the optional baseline to change.
          if (missingReference && selectedBaselineRunId) {
            setDiffReferenceUnavailable(true);
            try {
              const current = await apiFetch(`/projects/${projectId}/runs/${runId}`, { signal: controller.signal });
              if (!readIsCurrent(controller.signal, requestEpoch)) return;
              if (!current || typeof current.id !== "string" || current.id.toLowerCase() !== runId.toLowerCase()) throw new Error("The current run could not be reconfirmed from a matching record.");
              setRun(current as RunInfo);
              setRunScope(runRouteKey);
            } catch (confirmationError) {
              if (!readIsCurrent(controller.signal, requestEpoch) || isAbortError(confirmationError)) return;
              if (privateReadDenied(confirmationError)) { withdrawRunAccess(confirmationError); return; }
              setDiffError(`A referenced run is unavailable and the current run could not be reconfirmed. ${confirmationError instanceof Error ? confirmationError.message : "Retry when the API is available."}`);
              return;
            }
          } else if (privateReadDenied(err)) { withdrawRunAccess(err); return; }
          setDiffError(err.message);
        }
      })
      .finally(() => {
        if (readIsCurrent(controller.signal, requestEpoch)) setDiffLoading(false);
      });
    return () => controller.abort();
  }, [activeTab, projectId, reloadNonce, availableRun?.status, runId, selectedBaselineRunId, runRouteKey, privateReadsDenied]);

  const shouldPollRun = run?.status === "UPLOADED" || run?.status === "INGESTING";

  useSettledPolling({
    enabled: !!availableRun && shouldPollRun,
    scope: `${runRouteKey}:${reloadNonce}`,
    intervalMs: 4000,
    run: async (signal) => {
      const requestEpoch = readBoundary.current.epoch;
      try {
        const data = await apiFetch(`/projects/${projectId}/runs/${runId}`, { signal });
        if (readIsCurrent(signal, requestEpoch)) { setRun(data as RunInfo); setRunScope(runRouteKey); setRefreshWarning(null); }
      } catch (caught) {
        if (!readIsCurrent(signal, requestEpoch) || isAbortError(caught)) return;
        if (privateReadDenied(caught)) { withdrawRunAccess(caught); return; }
        setRefreshWarning(`Live run refresh is delayed; showing the last confirmed state. ${caught instanceof Error ? caught.message : "Retry when the API is available."}`);
        throw caught;
      }
    },
  });

  async function copyArtifactSha256() {
    if (!run?.artifact_sha256) return;
    try {
      await copyText(run.artifact_sha256);
      setArtifactCopyStatus("SHA-256 copied");
    } catch {
      setArtifactCopyStatus("Copy failed; select the hash manually.");
    }
  }

  function openIssueInSearch(issue: RunIssue) {
    browser.openIssueInSearch(issue);
    setActiveTab("search");
  }

  function openDiagnostics(category: DiagnosticCategory) {
    diagnostics.openDiagnostics(category);
    setActiveTab("issues");
  }

  function focusIssueEndpoint(issue: RunIssue) {
    browser.setEndpointSearch(issue.endpoint_key || "");
    setActiveTab("explore");
  }

  function retryRunData() {
    readBoundary.current = { route: runRouteKey, epoch: readBoundary.current.epoch + 1, denied: false };
    updateReadAdmission((value) => value + 1);
    setErrorRunRouteKey(null);
    setError(null);
    setRefreshWarning(null);
    setBaselineOptionsError(null);
    setDiffError(null);
    setReloadNonce((current) => current + 1);
  }

  async function createScalableComparison() {
    if (comparisonFlight.current || readBoundary.current.denied || readBoundary.current.route !== runRouteKey) return;
    if (diffReferenceUnavailable) return;
    if (!canCreateMaterializedComparison(projectRole, projectRoleStatus)) {
      setComparisonCreateError("Project operator or administrator access is required to start a materialized comparison.");
      return;
    }
    const baselineRunId = selectedBaselineRunId || runDiff?.baseline_run?.id || baselineOptions[0]?.id;
    if (!projectId || !runId || !baselineRunId) {
      setComparisonCreateError("Choose an available complete baseline before starting a scalable comparison.");
      return;
    }
    setCreatingComparison(true);
    comparisonFlight.current = true;
    const requestScope = runRouteKey;
    const requestAdmission = readBoundary.current.epoch;
    setComparisonCreateError(null);
    setComparisonOutcomeUnknown(false);
    try {
      const data = await apiFetch(`/projects/${encodeURIComponent(projectId)}/comparisons`, {
        method: "POST",
        body: JSON.stringify({
          current_run_id: runId,
          baseline_run_id: baselineRunId,
        }),
      });
      const comparisonId = typeof data?.id === "string" ? data.id : null;
      if (!comparisonId) throw new Error("The API accepted the request but did not return a comparison identifier.");
      if (currentRoute.current !== requestScope || readBoundary.current.epoch !== requestAdmission || readBoundary.current.denied) return;
      navigate(`/projects/${projectId}/comparisons/${comparisonId}`);
    } catch (caught) {
      if (currentRoute.current !== requestScope || readBoundary.current.epoch !== requestAdmission || readBoundary.current.denied) return;
      setComparisonCreateError(caught instanceof Error ? caught.message : "The comparison could not be started.");
      const status = caught && typeof caught === "object" && "status" in caught ? Number(caught.status) : null;
      setComparisonOutcomeUnknown(!status || status >= 500 || status === 408);
      if (status === 403) { setProjectRole(null); setProjectRoleStatus("error"); }
    } finally {
      comparisonFlight.current = false;
      if (currentRoute.current !== null) setCreatingComparison(false);
    }
  }

  function handleTabKeyDown(event: ReactKeyboardEvent<HTMLButtonElement>, tab: RunDetailTab) {
    const currentIndex = RUN_DETAIL_TABS.indexOf(tab);
    let nextIndex: number | null = null;
    if (event.key === "ArrowRight") nextIndex = (currentIndex + 1) % RUN_DETAIL_TABS.length;
    if (event.key === "ArrowLeft") nextIndex = (currentIndex - 1 + RUN_DETAIL_TABS.length) % RUN_DETAIL_TABS.length;
    if (event.key === "Home") nextIndex = 0;
    if (event.key === "End") nextIndex = RUN_DETAIL_TABS.length - 1;
    if (nextIndex === null) return;
    event.preventDefault();
    const nextTab = RUN_DETAIL_TABS[nextIndex];
    setActiveTab(nextTab);
    document.getElementById(`run-tab-${nextTab}`)?.focus();
  }

  function formatScopeValue(value: unknown): string {
    if (Array.isArray(value)) return value.join(", ");
    if (value && typeof value === "object") return JSON.stringify(value);
    return String(value);
  }

  const runStatus = useMemo(() => describeRunStatus(run), [run]);
  const targetScopeEntries = Object.entries(run?.target_scope || {}).filter(([, value]) => {
    if (Array.isArray(value)) return value.length > 0;
    return value !== null && value !== undefined && value !== "";
  });
  const runProvider = collectionContextProvider(run?.collection_context);
  const sharePointRun = runProvider === "sharepoint";
  const summaryChips = [
    { label: sharePointRun ? "Sites" : "Endpoints", value: run?.summary?.endpoints || 0, tone: "bg-slate-100 dark:bg-slate-800" },
    { label: sharePointRun ? "Libraries" : "Resources", value: run?.summary?.resources || 0, tone: "bg-slate-100 dark:bg-slate-800" },
    { label: "Items", value: run?.summary?.items || 0, tone: "bg-slate-100 dark:bg-slate-800" },
    {
      label: "Collection issues",
      value: issueCount,
      tone: issueCount > 0 ? "bg-rose-100 text-rose-700 dark:bg-rose-900/30 dark:text-rose-200" : "bg-slate-100 dark:bg-slate-800",
    },
    { label: "Connection observations", value: connectionCount, tone: "bg-slate-100 dark:bg-slate-800" },
  ];
  const activeDiffSummary = runDiff?.baseline_run ? runDiff.summary : null;
  const canCreateComparison = canCreateMaterializedComparison(projectRole, projectRoleStatus);
  const diffCurrentContext = runDiff?.current_run.collection_context || run?.collection_context;
  const diffBaselineContext = runDiff?.baseline_run?.collection_context;
  const diffContextCompatibility = runDiff?.baseline_run
    ? compareCollectionContexts(diffCurrentContext, diffBaselineContext)
    : null;
  const apiDiffCompatibility = runDiff?.comparison_compatibility;
  const diffComparisonWarning =
    runDiff?.baseline_run && apiDiffCompatibility && !apiDiffCompatibility.compatible
      ? {
          known: diffContextCompatibility?.known ?? true,
          reasons: [
            apiDiffCompatibility.warning || "The API determined that these collection contexts are not semantically equivalent.",
            ...(apiDiffCompatibility.mismatched_fields.length > 0
              ? [`Mismatched context fields: ${apiDiffCompatibility.mismatched_fields.join(", ")}.`]
              : []),
          ],
        }
      : runDiff?.baseline_run && !apiDiffCompatibility && diffContextCompatibility && !diffContextCompatibility.compatible
        ? diffContextCompatibility
        : null;
  const diffAbsenceClaimsSupported = Boolean(runDiff?.baseline_run) && !diffComparisonWarning;
  const currentOnlyResourceLabel = diffAbsenceClaimsSupported
    ? `New ${sharePointRun ? "Libraries" : "Resources"}`
    : `Current-only ${sharePointRun ? "Libraries" : "Resources"}`;
  const baselineOnlyResourceLabel = diffAbsenceClaimsSupported
    ? `Disappeared ${sharePointRun ? "Libraries" : "Resources"}`
    : `Baseline-only ${sharePointRun ? "Libraries" : "Resources"}`;

  if (!run || !availableRun) {
    const activeError = errorRunRouteKey === runRouteKey ? error : null;
    const displayingLoadingState = runLoading || !activeError;
    return (
      <section className="workspace">
        <div className="workspace-header">
          <div className="rounded-lg border border-slate-200 bg-white p-4 shadow-xs dark:border-slate-800 dark:bg-slate-950">
            <p className="text-[11px] font-semibold uppercase tracking-wider text-muted">Run explorer</p>
            <h1 className="mt-1 text-2xl font-semibold tracking-tight">{displayingLoadingState ? "Loading run details" : "Run details unavailable"}</h1>
            <p className="mt-2 break-all text-sm text-slate-600 dark:text-slate-300">Run ID: {runId || "Not available"}</p>
          </div>
        </div>
        <div className="workspace-section">
          <StatePanel
            actions={(
              <div className="flex flex-wrap justify-center gap-2">
                {activeError ? (
                  <button className="rounded-md bg-emerald-700 px-3 py-2 text-sm font-semibold text-white hover:bg-emerald-600" onClick={retryRunData} type="button">
                    Retry run details
                  </button>
                ) : null}
                <Link className="rounded-md border border-slate-300 px-3 py-2 text-sm font-semibold hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800" to="/projects">
                  Open projects
                </Link>
                {projectId ? (
                  <Link className="rounded-md border border-slate-300 px-3 py-2 text-sm font-semibold hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800" to={`/projects/${projectId}/inventory`}>
                    Open inventory
                  </Link>
                ) : null}
              </div>
            )}
            description={
              displayingLoadingState
                ? "Fetching the run record and its collection context. Operational facts will appear after the record is confirmed."
                : `${activeError || "The run record could not be loaded."} No run facts are being shown; retrying this read is safe.`
            }
            title={displayingLoadingState ? "Loading Run Details" : "Run Details Unavailable"}
            tone={displayingLoadingState ? "neutral" : "error"}
          />
        </div>
      </section>
    );
  }

  return (
    <section className="workspace">
      <div className="workspace-header gap-4">
        <div className="grid gap-4 xl:grid-cols-[minmax(0,1.45fr)_360px]">
          <div className="rounded-lg border border-slate-200 bg-white p-4 shadow-xs dark:border-slate-800 dark:bg-slate-950">
            <p className="text-[11px] font-semibold uppercase tracking-wider text-muted">Run explorer</p>
            <h1 className="mt-1 text-2xl font-semibold tracking-tight">{run?.name || "Run explorer"}</h1>
            <p className="mt-2 text-sm text-slate-600 dark:text-slate-300">Run ID: {runId}</p>
            {run?.description ? <p className="mt-3 max-w-3xl text-sm text-slate-600 dark:text-slate-300">{run.description}</p> : null}
            <div className="mt-4 flex flex-wrap gap-2">
              <Link
                className="rounded-2xl border border-slate-300 px-4 py-2 text-xs font-semibold uppercase tracking-[0.16em] transition hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
                to="/projects"
              >
                Open Dashboard
              </Link>
              {projectId ? (
                <Link
                  className="rounded-2xl border border-slate-300 px-4 py-2 text-xs font-semibold uppercase tracking-[0.16em] transition hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
                  to={`/projects/${projectId}/inventory`}
                >
                  Project Inventory
                </Link>
              ) : null}
            </div>
            {run ? (
              <div className="mt-4 flex flex-wrap gap-2">
                {summaryChips.map((chip) => (
                  <span className={`rounded-full px-3 py-1 text-[11px] font-semibold uppercase tracking-[0.16em] ${chip.tone}`} key={chip.label}>
                    {chip.label}: {chip.value.toLocaleString()}
                  </span>
                ))}
              </div>
            ) : null}
          </div>

          <div className="rounded-lg border border-slate-200 bg-white p-4 shadow-xs dark:border-slate-800 dark:bg-slate-950">
            <p className="text-[11px] font-semibold uppercase tracking-wider text-muted">Run status</p>
            {run ? (
              <>
                <div className="mt-2 flex items-center gap-3">
                  <span className={`rounded-full px-3 py-1 text-xs font-semibold ${RUN_STATUS_COLORS[run.status] || "bg-slate-200 text-slate-900"}`}>
                    {run.status}
                  </span>
                  <span className="text-sm text-muted">Created {new Date(run.created_at).toLocaleString()}</span>
                </div>
                <p className="mt-4 text-base font-semibold">{runStatus.headline}</p>
                <p className="mt-2 text-sm text-slate-600 dark:text-slate-300">{runStatus.detail}</p>
                <div className="mt-4">
                  <HonestProgress label="Run ingest status" state={runStatus.progressState} toneClassName={runStatus.progressTone} />
                </div>
                <div className="mt-4 space-y-3 rounded-2xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-slate-900/80">
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div>
                      <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">{runStatus.metaLabel}</p>
                      <p className="mt-1 text-sm font-semibold">{runStatus.metaValue}</p>
                    </div>
                    <div>
                      <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">Collection issues</p>
                      <p className="mt-1 text-sm font-semibold">{issueCount.toLocaleString()}</p>
                    </div>
                  </div>
                  {runStatus.lastError ? (
                    <div>
                      <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">Last worker error</p>
                      <p className="mt-1 text-sm text-rose-700 dark:text-rose-300">{runStatus.lastError}</p>
                    </div>
                  ) : null}
                  <div>
                    <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">Baseline</p>
                    <p className="mt-1 text-sm font-semibold">
                      {runDiff?.baseline_run
                        ? runDiff.baseline_run.name
                        : activeTab === "diff" && diffLoading
                          ? "Loading bounded preview baseline"
                          : "Open Diff to load the bounded preview"}
                    </p>
                  </div>
                  {activeDiffSummary ? (
                    <div className="grid gap-3 sm:grid-cols-2">
                      <div>
                        <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">{currentOnlyResourceLabel}</p>
                        <p className="mt-1 text-sm font-semibold">{activeDiffSummary.new_shares.toLocaleString()}</p>
                      </div>
                      <div>
                        <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">{diffAbsenceClaimsSupported ? `Changed ${sharePointRun ? "Libraries" : "Resources"}` : "Observed snapshot differences"}</p>
                        <p className="mt-1 text-sm font-semibold">{activeDiffSummary.changed_shares.toLocaleString()}</p>
                      </div>
                    </div>
                  ) : null}
                </div>
              </>
            ) : (
              <p className="mt-2 text-sm text-muted">Loading run details.</p>
            )}
          </div>
        </div>

        {run ? <CollectionContextPanel context={run.collection_context} /> : null}

        <div aria-label="Run explorer sections" className="run-detail-tabs" role="tablist">
          {RUN_DETAIL_TABS.map((tab) => (
            <button
              aria-controls={`run-panel-${tab}`}
              aria-selected={activeTab === tab}
              className={`rounded-md border px-3 py-2 text-sm font-semibold transition ${
                activeTab === tab
                  ? "border-emerald-600 bg-emerald-50 text-emerald-900 dark:bg-emerald-900/20 dark:text-emerald-100"
                  : "border-transparent text-slate-600 hover:bg-slate-100 dark:text-slate-300 dark:hover:bg-slate-800"
              }`}
              id={`run-tab-${tab}`}
              key={tab}
              onClick={() => setActiveTab(tab)}
              onKeyDown={(event) => handleTabKeyDown(event, tab)}
              role="tab"
              tabIndex={activeTab === tab ? 0 : -1}
              type="button"
            >
              {RUN_DETAIL_TAB_COPY[tab].label}
              {tab === "issues" && issueCount > 0 ? <span aria-label={`${issueCount.toLocaleString()} collection issues`} className="ml-2 rounded-full bg-rose-100 px-1.5 py-0.5 text-[10px] text-rose-700 dark:bg-rose-900/40 dark:text-rose-200">{issueCount.toLocaleString()}</span> : null}
            </button>
          ))}
        </div>
        <p className="text-xs text-muted dark:text-slate-400">{RUN_DETAIL_TAB_COPY[activeTab].description}</p>

        {error ? (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl bg-rose-100 p-3 text-sm text-rose-700 dark:bg-rose-900/20 dark:text-rose-200" role="alert">
            <span>{error}</span>
            <button className="rounded-md border border-current px-3 py-2 text-xs font-semibold" onClick={retryRunData} type="button">Retry run data</button>
          </div>
        ) : null}
        {refreshWarning ? (
          <StatusBanner tone="warning" title="Live run state may be stale">
            <p>{refreshWarning}</p>
            <button className="mt-2 rounded-md border border-current px-3 py-2 text-xs font-semibold" onClick={retryRunData} type="button">
              Retry live state
            </button>
          </StatusBanner>
        ) : null}
      </div>

      {activeTab === "overview" ? (
        <div aria-labelledby="run-tab-overview" className="workspace-section space-y-4" id="run-panel-overview" role="tabpanel" tabIndex={0}>
          <div className="grid gap-4 xl:grid-cols-[minmax(0,1.2fr)_360px]">
            <div className="workspace-card space-y-4">
              <div>
                <h2 className="text-lg font-semibold">Run Summary</h2>
                <p className="mt-1 text-sm text-slate-600 dark:text-slate-300">
                  Use the tabs below to move between collection issue review, diff analysis, hierarchical exploration, and targeted search without losing operational context.
                </p>
              </div>
              {issueCount > 0 ? (
                <StatusBanner tone="warning" title="Recorded Collection Issues">
                  <div className="space-y-3">
                    <p>
                      {issueCount.toLocaleString()} warning or error record{issueCount === 1 ? "" : "s"} {issueCount === 1 ? "was" : "were"} captured during ingest.
                    </p>
                    <div className="flex flex-wrap gap-2">
                      <button
                        className="rounded-2xl bg-slate-900 px-4 py-2 text-xs font-semibold uppercase tracking-[0.16em] text-white transition hover:bg-slate-800 dark:bg-slate-100 dark:text-slate-900 dark:hover:bg-white"
                        onClick={() => openDiagnostics("issue")}
                        type="button"
                      >
                        Review Collection Issues
                      </button>
                      {issuePreview.map((issue) => (
                        <button
                          className={`rounded-full border px-3 py-1 text-[11px] font-semibold uppercase tracking-[0.16em] ${issueSeverityTone(issue)}`}
                          key={issue.id}
                          onClick={() => {
                            openDiagnostics("issue");
                            setSelectedIssueId(issue.id);
                          }}
                          type="button"
                        >
                          {issue.code}
                        </button>
                      ))}
                    </div>
                    {issuePreview.length > 0 ? (
                      <div className="grid gap-3">
                        {issuePreview.map((issue) => (
                          <button
                            className="rounded-2xl border border-amber-300/80 bg-white/60 px-4 py-3 text-left transition hover:bg-white/90 dark:border-amber-900/40 dark:bg-slate-950/30 dark:hover:bg-slate-950/50"
                            key={`preview:${issue.id}`}
                            onClick={() => {
                              openDiagnostics("issue");
                              setSelectedIssueId(issue.id);
                            }}
                            type="button"
                          >
                            <div className="flex flex-wrap items-center gap-2">
                              <span className={`rounded-full border px-2 py-1 text-[10px] font-semibold uppercase tracking-[0.16em] ${issueSeverityTone(issue)}`}>
                                {issueSeverityLabel(issue)}
                              </span>
                              <span className="text-xs font-semibold uppercase tracking-[0.16em] text-slate-600 dark:text-slate-300">{issue.code}</span>
                            </div>
                            <p className="mt-2 text-sm font-semibold text-slate-900 dark:text-slate-100">{issue.message}</p>
                            <div className="mt-2 space-y-1 text-xs text-slate-600 dark:text-slate-300">
                              {issue.endpoint_key ? <p>{sharePointRun ? "Site" : "Host"}: {issue.endpoint_key}</p> : null}
                              {issue.resource_name ? <p>{sharePointRun ? "Library" : "Resource"}: {issue.resource_name}</p> : null}
                              {issue.path ? <p className="font-mono break-all">{issue.path}</p> : null}
                            </div>
                          </button>
                        ))}
                      </div>
                    ) : null}
                  </div>
                </StatusBanner>
              ) : run?.status === "INGESTING" ? (
                <StatusBanner tone="info" title="Live Ingest Status">
                  <p>The worker is actively parsing this artifact. Open Diagnostics to review collection issues and connection observations as they arrive.</p>
                </StatusBanner>
              ) : null}
              {connectionCount > 0 ? (
                <div className="rounded-2xl border border-slate-200 bg-slate-50 p-4 text-slate-700 dark:border-slate-800 dark:bg-slate-900/60 dark:text-slate-300">
                  <h3 className="text-sm font-semibold">Connection observations</h3>
                  <p className="mt-2 text-sm">{connectionCount.toLocaleString()} connection observation{connectionCount === 1 ? "" : "s"} recorded. {CONNECTION_OBSERVATION_DESCRIPTION}</p>
                  <button className="mt-3 rounded-md border border-slate-300 px-3 py-2 text-xs font-semibold hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800" onClick={() => openDiagnostics("connection_observation")} type="button">
                    View connection observations
                  </button>
                </div>
              ) : null}
              {targetScopeEntries.length > 0 ? (
                <div>
                  <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">Target Scope</p>
                  <div className="mt-2 flex flex-wrap gap-2">
                    {targetScopeEntries.map(([key, value]) => (
                      <span className="rounded-full bg-slate-100 px-3 py-1 text-xs dark:bg-slate-800" key={key}>
                        {key}: {formatScopeValue(value)}
                      </span>
                    ))}
                  </div>
                </div>
              ) : null}
              <div className="flex flex-wrap gap-2">
                <button
                  className="rounded-2xl bg-slate-900 px-4 py-2 text-xs font-semibold uppercase tracking-[0.16em] text-white transition hover:bg-slate-800 dark:bg-slate-100 dark:text-slate-900 dark:hover:bg-white"
                  onClick={() => setActiveTab("diff")}
                  type="button"
                >
                  Review Diff
                </button>
                <button
                  className="rounded-2xl border border-slate-300 px-4 py-2 text-xs font-semibold uppercase tracking-[0.16em] transition hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
                  onClick={() => setActiveTab("explore")}
                  type="button"
                >
                  Explore Run
                </button>
                <button
                  className="rounded-2xl border border-slate-300 px-4 py-2 text-xs font-semibold uppercase tracking-[0.16em] transition hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
                  onClick={() => openDiagnostics("issue")}
                  type="button"
                >
                  Open Collection Issues
                </button>
                <button
                  className="rounded-2xl border border-slate-300 px-4 py-2 text-xs font-semibold uppercase tracking-[0.16em] transition hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
                  onClick={() => setActiveTab("search")}
                  type="button"
                >
                  Search Items
                </button>
              </div>
            </div>

            <div className="workspace-card space-y-4">
              <div>
                <h2 className="text-lg font-semibold">Operational Snapshot</h2>
                <p className="mt-1 text-sm text-slate-600 dark:text-slate-300">
                  Queue state, worker checkpoint, and run-to-run context in one place for triage.
                </p>
              </div>
              <div className="grid gap-3 sm:grid-cols-2">
                <div className="rounded-2xl border border-slate-200 bg-slate-50 p-3 dark:border-slate-800 dark:bg-slate-900/80">
                  <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">Artifact size</p>
                  <p className="mt-1 text-sm font-semibold">{run?.artifact_size ? formatBytes(run.artifact_size) : "Not uploaded"}</p>
                </div>
                <div className="rounded-2xl border border-slate-200 bg-slate-50 p-3 dark:border-slate-800 dark:bg-slate-900/80">
                  <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">Worker checkpoint</p>
                  <p className="mt-1 text-sm font-semibold">
                    {parseLineOffset(run?.ingest_progress) > 0 ? `Line ${parseLineOffset(run?.ingest_progress).toLocaleString()}` : "No checkpoint yet"}
                  </p>
                </div>
                <div className="rounded-2xl border border-slate-200 bg-slate-50 p-3 dark:border-slate-800 dark:bg-slate-900/80">
                  <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">Content type</p>
                  <p className="mt-1 truncate text-sm font-semibold" title={run?.artifact_content_type || undefined}>{run?.artifact_content_type || "Not recorded"}</p>
                </div>
                <div className="rounded-2xl border border-slate-200 bg-slate-50 p-3 dark:border-slate-800 dark:bg-slate-900/80">
                  <div className="flex items-center justify-between gap-2">
                    <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">Artifact SHA-256</p>
                    {run?.artifact_sha256 ? <button className="rounded border border-slate-300 px-2 py-1 text-[10px] font-semibold hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800" onClick={copyArtifactSha256} type="button">Copy</button> : null}
                  </div>
                  <code className="mt-1 block truncate font-mono text-xs" title={run?.artifact_sha256 || undefined}>{run?.artifact_sha256 || "Not recorded"}</code>
                  {artifactCopyStatus ? <p aria-live="polite" className="mt-1 text-xs text-muted">{artifactCopyStatus}</p> : null}
                </div>
              </div>
              {diffLoading ? <p className="text-sm text-muted">Loading baseline comparison.</p> : null}
              {diffError ? <p className="rounded-2xl bg-rose-100 p-3 text-sm text-rose-700 dark:bg-rose-900/20 dark:text-rose-200">{diffError}</p> : null}
              {runDiff?.baseline_run ? (
                <div className="space-y-3">
                  <div className="rounded-2xl border border-slate-200 bg-slate-50 p-3 dark:border-slate-800 dark:bg-slate-900/80">
                    <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">Baseline Run</p>
                    <p className="mt-1 text-sm font-semibold">{runDiff.baseline_run.name}</p>
                    <p className="mt-1 text-xs text-muted">
                      {runDiff.baseline_run.created_at ? new Date(runDiff.baseline_run.created_at).toLocaleString() : "unknown time"}
                    </p>
                  </div>
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div className="rounded-2xl border border-slate-200 bg-slate-50 p-3 dark:border-slate-800 dark:bg-slate-900/80">
                      <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">{currentOnlyResourceLabel}</p>
                      <p className="mt-1 text-xl font-semibold">{runDiff.summary.new_shares.toLocaleString()}</p>
                    </div>
                    <div className="rounded-2xl border border-slate-200 bg-slate-50 p-3 dark:border-slate-800 dark:bg-slate-900/80">
                      <p className="text-[11px] font-semibold uppercase tracking-[0.18em] text-muted">
                        {diffAbsenceClaimsSupported ? "Added Items" : "Current-only Items"}
                      </p>
                      <p className="mt-1 text-xl font-semibold">{runDiff.summary.added_items.toLocaleString()}</p>
                    </div>
                  </div>
                </div>
              ) : (
                !diffLoading && <p className="text-sm text-muted dark:text-slate-400">No earlier complete run is available for comparison yet.</p>
              )}
              <RunActivityPanel projectId={projectId} runId={runId} status={run?.status} errorCount={run?.summary?.errors} reloadNonce={reloadNonce} formatBytes={formatBytes} />
            </div>
          </div>
        </div>
      ) : null}

      {activeTab === "issues" ? <RunDiagnosticsPanel diagnostics={diagnostics} onCompare={() => setActiveTab("diff")} onFocusEndpoint={focusIssueEndpoint} onRetry={retryRunData} onSearch={openIssueInSearch} runStatus={run.status} sharePointRun={sharePointRun} /> : null}

      {activeTab === "diff" ? (
        <div aria-labelledby="run-tab-diff" className="workspace-section space-y-4" id="run-panel-diff" role="tabpanel" tabIndex={0}>
          <div className="workspace-card">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h2 className="text-lg font-semibold">Bounded item-change preview</h2>
                <p className="mt-1 text-sm text-slate-600 dark:text-slate-300">
                  Preview exact item churn for runs within the legacy comparison envelope. Start a scalable comparison for paginated resource-level investigation.
                </p>
              </div>
              <div className="grid min-w-[280px] gap-2">
                <label className="block text-xs font-semibold uppercase tracking-wide text-muted">
                  Baseline run
                  <select
                    aria-describedby={baselineOptionsError ? "baseline-options-error" : "baseline-options-help"}
                    className="mt-1 w-full rounded-2xl border border-slate-300 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-900"
                    disabled={run?.status !== "COMPLETE"}
                    value={selectedBaselineRunId}
                    onChange={(event) => {
                      setSelectedBaselineRunId(event.target.value);
                      setDiffReferenceUnavailable(false);
                      setComparisonCreateError(null);
                    }}
                  >
                    <option value="">Nearest previous complete run</option>
                    {selectedBaselineRunId && !baselineOptions.some((candidate) => candidate.id === selectedBaselineRunId) ? <option value={selectedBaselineRunId}>Selected baseline {selectedBaselineRunId} (outside current list)</option> : null}
                    {baselineOptions.map((candidate) => (
                      <option key={candidate.id} value={candidate.id}>
                        {candidate.name} [{candidate.status}] {new Date(candidate.created_at).toLocaleString()}
                      </option>
                    ))}
                  </select>
                  <span className="mt-1 block text-[11px] font-normal normal-case tracking-normal text-muted" id="baseline-options-help">
                    Bounded to the 200 most recent runs. Automatic preview chooses the nearest prior complete run.
                  </span>
                </label>
                <button
                  aria-describedby="comparison-create-access-help"
                  className="inventory-button-primary"
                  disabled={!canCreateComparison || projectRoleStatus !== "ready" || creatingComparison || diffReferenceUnavailable || run?.status !== "COMPLETE" || (!selectedBaselineRunId && !runDiff?.baseline_run?.id && baselineOptions.length === 0)}
                  onClick={createScalableComparison}
                  type="button"
                >
                  {creatingComparison ? "Starting comparison…" : "Start scalable resource comparison"}
                </button>
                <p className="text-[11px] leading-4 text-muted dark:text-slate-400" id="comparison-create-access-help">
                  {projectRoleStatus === "loading" || projectRoleStatus === "idle"
                    ? "Checking permission to create a materialized comparison…"
                    : projectRoleStatus === "error"
                      ? "Comparison creation remains disabled because project access could not be confirmed."
                      : canCreateComparison
                        ? `Authorized as project ${projectRole}. Creating a comparison schedules server-side work.`
                        : projectRole === "viewer"
                          ? "Viewer access can inspect existing comparisons. Project operator or administrator access is required to create one."
                          : "The recorded project role does not permit comparison creation. Project operator or administrator access is required."}
                </p>
              </div>
            </div>

            {projectRoleStatus === "error" ? (
              <div className="mt-3">
                <StatusBanner tone="warning" title="Comparison creation access unavailable">
                  <p>The project role lookup failed. Existing run data remains available, but the stateful comparison action is disabled.</p>
                  <button className="mt-2 rounded-md border border-current px-3 py-2 text-xs font-semibold" onClick={() => setProjectRoleReloadNonce((value) => value + 1)} type="button">Retry access check</button>
                </StatusBanner>
              </div>
            ) : null}

            {comparisonCreateError ? (
              <div className="mt-3">
                <StatusBanner tone="error" title="Comparison could not be started">
                  <p>{comparisonCreateError}</p>
                  <p className="mt-1">{comparisonOutcomeUnknown ? "The creation outcome could not be confirmed. The request was not replayed; check comparison history before trying again." : "No comparison page was opened. Review the recorded response and baseline before trying again."}</p>
                  <Link className="mt-2 inline-flex underline" to={`/projects/${projectId}/changes`}>Check comparison history</Link>
                </StatusBanner>
              </div>
            ) : null}

            {baselineOptionsError ? (
              <div className="mt-3" id="baseline-options-error">
                <StatusBanner tone="warning" title="Recent baseline choices unavailable">
                  <p>{baselineOptionsError}</p>
                  <p className="mt-1">Automatic nearest-baseline comparison remains available. Retry to restore the manual selector.</p>
                  <button className="mt-2 rounded-md border border-current px-3 py-2 text-xs font-semibold" onClick={retryRunData} type="button">
                    Retry baseline choices
                  </button>
                </StatusBanner>
              </div>
            ) : null}

            {run && run.status !== "COMPLETE" ? (
              <div className="mt-3">
                {run.status === "UPLOADED" || run.status === "INGESTING" ? (
                  <StatusBanner tone="warning" title="Comparison waits for active ingest">
                    <p>
                      This run is {run.status.toLowerCase().replaceAll("_", " ")}. Diff totals would be incomplete, so this page will keep checking and load the comparison after ingestion completes.
                    </p>
                  </StatusBanner>
                ) : run.status === "PENDING_UPLOAD" ? (
                  <StatusBanner tone="info" title="Upload required before comparison">
                    <p>This run has no accepted artifact yet. Upload an artifact and complete ingestion before a run-to-run comparison is available.</p>
                  </StatusBanner>
                ) : run.status === "FAILED" ? (
                  <StatusBanner tone="error" title="Comparison unavailable for failed run">
                    <p>Ingestion did not complete, so no trustworthy diff can be generated. Review the recorded collection issue and submit a corrected artifact as a new run.</p>
                  </StatusBanner>
                ) : (
                  <StatusBanner tone="info" title="Comparison is not available">
                    <p>This run is {run.status.toLowerCase().replaceAll("_", " ")}. A comparison is available only after the run reaches complete.</p>
                  </StatusBanner>
                )}
              </div>
            ) : null}

            {diffLoading ? <p className="mt-3 text-sm text-muted">Loading run diff.</p> : null}
            {diffError ? (
              <div className="mt-3">
                <StatusBanner tone="error" title="Run comparison unavailable">
                  <p>{diffError}</p>
                  {diffReferenceUnavailable ? <p className="mt-1">A referenced run is unavailable. Choose another baseline or refresh run details before starting a comparison.</p> : null}
                  <p className="mt-1">No comparison result is being shown. Retrying this read is safe.</p>
                  <button className="mt-2 rounded-md border border-current px-3 py-2 text-xs font-semibold" onClick={retryRunData} type="button">
                    Retry comparison
                  </button>
                </StatusBanner>
              </div>
            ) : null}

            {diffComparisonWarning ? (
              <div className="mt-3">
                <StatusBanner
                  tone="warning"
                  title={diffComparisonWarning.known ? "Collection perspectives are not directly comparable" : "Comparison context could not be verified"}
                >
                  <p>
                    Snapshot differences are shown as current-only or baseline-only observations. They do not prove that a resource appeared, disappeared, or changed access when collection scope differs or is unknown.
                  </p>
                  <ul className="mt-2 list-disc space-y-1 pl-5">
                    {diffComparisonWarning.reasons.map((reason) => <li key={reason}>{reason}</li>)}
                  </ul>
                </StatusBanner>
              </div>
            ) : null}

            {runDiff && !diffLoading ? (
              runDiff.baseline_run ? (
                <div className="mt-4 space-y-4">
                  <div className="grid gap-3 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
                    <div className="rounded-2xl border border-slate-300 p-3 text-sm dark:border-slate-700">
                      <p className="text-xs font-semibold uppercase tracking-wide text-muted">Baseline</p>
                      <p className="mt-1 font-semibold">{runDiff.baseline_run.name}</p>
                      <p className="mt-1 text-xs text-muted">
                        {runDiff.baseline_run.status} •{" "}
                        {runDiff.baseline_run.created_at ? new Date(runDiff.baseline_run.created_at).toLocaleString() : "unknown time"}
                      </p>
                    </div>
                    <div className="rounded-2xl border border-slate-300 p-3 text-sm dark:border-slate-700">
                      <p className="text-xs font-semibold uppercase tracking-wide text-muted">Current</p>
                      <p className="mt-1 font-semibold">{runDiff.current_run.name}</p>
                      <p className="mt-1 text-xs text-muted">
                        {runDiff.current_run.status} •{" "}
                        {runDiff.current_run.created_at ? new Date(runDiff.current_run.created_at).toLocaleString() : "unknown time"}
                      </p>
                    </div>
                  </div>

                  <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-6">
                    <div className="rounded-2xl border border-slate-300 p-3 dark:border-slate-700">
                      <p className="text-[11px] uppercase tracking-wide text-muted">{currentOnlyResourceLabel}</p>
                      <p className="mt-1 text-2xl font-semibold">{runDiff.summary.new_shares}</p>
                    </div>
                    <div className="rounded-2xl border border-slate-300 p-3 dark:border-slate-700">
                      <p className="text-[11px] uppercase tracking-wide text-muted">{baselineOnlyResourceLabel}</p>
                      <p className="mt-1 text-2xl font-semibold">{runDiff.summary.disappeared_shares}</p>
                    </div>
                    <div className="rounded-2xl border border-slate-300 p-3 dark:border-slate-700">
                      <p className="text-[11px] uppercase tracking-wide text-muted">{diffAbsenceClaimsSupported ? `Changed ${sharePointRun ? "Libraries" : "Resources"}` : "Observed resource differences"}</p>
                      <p className="mt-1 text-2xl font-semibold">{runDiff.summary.changed_shares}</p>
                    </div>
                    <div className="rounded-2xl border border-slate-300 p-3 dark:border-slate-700">
                      <p className="text-[11px] uppercase tracking-wide text-muted">{diffAbsenceClaimsSupported ? "Added Items" : "Current-only Items"}</p>
                      <p className="mt-1 text-2xl font-semibold">{runDiff.summary.added_items}</p>
                    </div>
                    <div className="rounded-2xl border border-slate-300 p-3 dark:border-slate-700">
                      <p className="text-[11px] uppercase tracking-wide text-muted">{diffAbsenceClaimsSupported ? "Removed Items" : "Baseline-only Items"}</p>
                      <p className="mt-1 text-2xl font-semibold">{runDiff.summary.removed_items}</p>
                    </div>
                    <div className="rounded-2xl border border-slate-300 p-3 dark:border-slate-700">
                      <p className="text-[11px] uppercase tracking-wide text-muted">Moved / Renamed</p>
                      <p className="mt-1 text-2xl font-semibold">{runDiff.summary.moved_items || 0}</p>
                    </div>
                  </div>
                  {runDiff.truncation?.truncated ? (
                    <StatusBanner tone="warning" title="Detail lists are truncated">
                      <p>
                        Summary totals are exact for the two returned snapshots, but interpretability still depends on collection compatibility. Each affected detail section shows at most {runDiff.truncation.detail_limit.toLocaleString()} records to keep this comparison responsive.
                      </p>
                    </StatusBanner>
                  ) : null}
                </div>
              ) : (
                <p className="mt-3 text-sm text-muted dark:text-slate-400">No earlier complete run is available for comparison yet.</p>
              )
            ) : null}
          </div>

          {runDiff?.baseline_run ? (
            <div className="grid gap-4 xl:grid-cols-3">
              <div className="workspace-card">
                <h3 className="text-base font-semibold">{currentOnlyResourceLabel}</h3>
                <p className="mt-1 text-xs text-muted">{diffAbsenceClaimsSupported ? "Resources present now but absent in the authoritative baseline scope." : "Resources observed in the current snapshot but not in the baseline snapshot; collection scope cannot prove they are new."}</p>
                <ul className="mt-3 max-h-[320px] space-y-2 overflow-auto">
                  {runDiff.new_shares.length === 0 ? <li className="text-sm text-muted">{diffAbsenceClaimsSupported ? "No newly discovered resources." : "No current-only resources in these snapshots."}</li> : null}
                  {runDiff.new_shares.map((share) => (
                    <li className="rounded-2xl border border-slate-300 p-3 text-xs dark:border-slate-700" key={`${share.endpoint_key}:${share.provider_resource_id || share.share_name}`}>
                      <div className="font-semibold">{share.share_name}</div>
                      <div className="mt-1 text-muted">{share.endpoint_key}</div>
                      <div className="mt-1 flex flex-wrap items-center gap-2 text-muted">
                        <ProviderBadge provider={share.share_type} /> <span>{share.access_level || "unknown access"} • {share.item_count} item(s)</span>
                      </div>
                    </li>
                  ))}
                </ul>
              </div>

              <div className="workspace-card">
                <h3 className="text-base font-semibold">{baselineOnlyResourceLabel}</h3>
                <p className="mt-1 text-xs text-muted">{diffAbsenceClaimsSupported ? "Resources present in the authoritative baseline scope and absent now." : "Resources observed in the baseline snapshot but not in the current snapshot; collection scope cannot prove they disappeared."}</p>
                <ul className="mt-3 max-h-[320px] space-y-2 overflow-auto">
                  {runDiff.disappeared_shares.length === 0 ? <li className="text-sm text-muted">{diffAbsenceClaimsSupported ? "No disappeared resources." : "No baseline-only resources in these snapshots."}</li> : null}
                  {runDiff.disappeared_shares.map((share) => (
                    <li className="rounded-2xl border border-slate-300 p-3 text-xs dark:border-slate-700" key={`${share.endpoint_key}:${share.provider_resource_id || share.share_name}`}>
                      <div className="font-semibold">{share.share_name}</div>
                      <div className="mt-1 text-muted">{share.endpoint_key}</div>
                      <div className="mt-1 flex flex-wrap items-center gap-2 text-muted">
                        <ProviderBadge provider={share.share_type} /> <span>{share.access_level || "unknown access"} • {share.item_count} item(s)</span>
                      </div>
                    </li>
                  ))}
                </ul>
              </div>

              <div className="workspace-card">
                <h3 className="text-base font-semibold">{diffAbsenceClaimsSupported ? "Resource Changes" : "Observed Snapshot Differences"}</h3>
                <p className="mt-1 text-xs text-muted">{diffAbsenceClaimsSupported ? "Resources that remained in authoritative scope but changed contents or observed access between runs." : "Differences between the returned snapshots; incompatible collection scope prevents a definitive change claim."}</p>
                <ul className="mt-3 max-h-[320px] space-y-2 overflow-auto">
                  {runDiff.item_churn.length === 0 ? <li className="text-sm text-muted">{diffAbsenceClaimsSupported ? "No resource changes detected." : "No snapshot differences detected."}</li> : null}
                  {runDiff.item_churn.map((share) => (
                    <li className="rounded-2xl border border-slate-300 p-3 text-xs dark:border-slate-700" key={`${share.endpoint_key}:${share.share_name}`}>
                      <div className="font-semibold">{share.share_name}</div>
                      <div className="mt-1 text-muted">{share.endpoint_key}</div>
                      <div className="mt-1 text-muted">
                        {diffAbsenceClaimsSupported
                          ? `+${share.added_items} / -${share.removed_items} / ↔${share.moved_items || 0} item(s)`
                          : `${share.added_items} current-only / ${share.removed_items} baseline-only / ${share.moved_items || 0} paired path difference(s)`}
                      </div>
                      {share.access_level_changed ? (
                        <div className="mt-2 rounded-xl bg-amber-50 px-2.5 py-2 text-amber-900 dark:bg-amber-950/40 dark:text-amber-200">
                          {diffAbsenceClaimsSupported ? "Observed access changed" : "The snapshots report different access labels"} from {(share.previous_access_level || "unknown").replaceAll("_", " ")} to {(share.access_level || "unknown").replaceAll("_", " ")}.
                        </div>
                      ) : null}
                      {share.added_examples.length > 0 ? (
                        <div className="mt-2">
                          <p className="font-semibold text-emerald-700 dark:text-emerald-300">{diffAbsenceClaimsSupported ? "Added" : "Current-only"}</p>
                          <ul className="mt-1 space-y-1 text-muted">
                            {share.added_examples.map((path) => (
                              <li className="break-all font-mono" key={`add:${share.endpoint_key}:${share.share_name}:${path}`}>
                                {path}
                              </li>
                            ))}
                          </ul>
                        </div>
                      ) : null}
                      {share.removed_examples.length > 0 ? (
                        <div className="mt-2">
                          <p className="font-semibold text-rose-700 dark:text-rose-300">{diffAbsenceClaimsSupported ? "Removed" : "Baseline-only"}</p>
                          <ul className="mt-1 space-y-1 text-muted">
                            {share.removed_examples.map((path) => (
                              <li className="break-all font-mono" key={`remove:${share.endpoint_key}:${share.share_name}:${path}`}>
                                {path}
                              </li>
                            ))}
                          </ul>
                        </div>
                      ) : null}
                      {(share.moved_examples?.length || 0) > 0 ? (
                        <div className="mt-2">
                          <p className="font-semibold text-sky-700 dark:text-sky-300">{diffAbsenceClaimsSupported ? "Moved or renamed" : "Paired path differences"}</p>
                          <ul className="mt-1 space-y-1 text-muted">
                            {share.moved_examples?.map((example, index) => {
                              const text =
                                typeof example === "string"
                                  ? example
                                  : example.from_path && example.to_path
                                    ? `${example.from_path} → ${example.to_path}`
                                    : example.path || example.provider_item_id || "Move recorded";
                              return <li className="break-all font-mono" key={`move:${share.endpoint_key}:${share.share_name}:${index}`}>{text}</li>;
                            })}
                          </ul>
                        </div>
                      ) : null}
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          ) : null}
        </div>
      ) : null}

      {activeTab === "explore" ? <RunExplorePanel browser={browser} onOpenEvidence={setSelectedEvidenceResource} onRetry={retryRunData} /> : null}
      {activeTab === "search" ? <RunSearchPanel browser={browser} onRetry={retryRunData} /> : null}

      {projectId && runId && selectedEvidenceResource ? (
        <AccessEvidencePanel
          onClose={() => setSelectedEvidenceResource(null)}
          projectId={projectId}
          resourceId={selectedEvidenceResource}
          resourceName={browser.resources.find((resource) => resource.id === selectedEvidenceResource)?.name || `Resource ${selectedEvidenceResource}`}
          runId={runId}
        />
      ) : null}
    </section>
  );
}
