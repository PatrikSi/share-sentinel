import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { apiFetch } from "@/lib/api";
import { authenticatedSessionIdentity, useSession, useSessionGeneration } from "@/lib/auth";
import {
  identityEdges,
  identityExplanation,
  identityNodes,
  identityPaths,
  identityReadFailure,
  identitySnapshots,
  type IdentityEdgePage,
  type IdentityMembershipPaths,
  type IdentityNode,
  type IdentityNodePage,
  type IdentityReadScope,
  type IdentityResourceExplanation,
  type IdentitySnapshot,
  type IdentitySnapshotList,
} from "@/lib/identity-evidence";
import { useLatestQuery } from "@/lib/use-latest-query";

type Scoped<T> = { scope: string; key: string; value: T };
type Query<T> = ReturnType<typeof useLatestQuery<Scoped<T> | null>>;
type ReadName = "snapshots" | "subjects" | "groups" | "edges" | "paths" | "explanation";
type Failure = ReturnType<typeof identityReadFailure>;
type Page = { cursor: string | null; history: Array<string | null> };
const FIRST: Page = { cursor: null, history: [] };
const statusOf = (error: unknown) =>
  error && typeof error === "object" && "status" in error ? error.status : null;
const codeOf = (error: unknown) =>
  error && typeof error === "object" && "detailCode" in error ? error.detailCode : null;

export function useIdentityEvidence({
  projectId,
  runId,
  resourceId,
  onAccessDenied,
}: {
  projectId: string;
  runId: string;
  resourceId: number;
  onAccessDenied: () => void;
}) {
  const session = useSession(),
    generation = useSessionGeneration();
  const scope = `${session.user?.id || ""}:${generation}:${projectId}:${runId}:${resourceId}`;
  const currentScope = useRef(scope);
  currentScope.current = scope;
  const deniedCallback = useRef(onAccessDenied);
  deniedCallback.current = onAccessDenied;
  const mounted = useRef(true),
    denied = useRef<string | null>(null);
  const requestSequence = useRef(0),
    metadataSequence = useRef(0);
  const [withdrawn, setWithdrawn] = useState<string | null>(null);
  const [selectedSnapshot, setSelectedSnapshot] = useState<Scoped<IdentitySnapshot> | null>(null);
  const [selectedSubject, setSelectedSubject] = useState<Scoped<IdentityNode> | null>(null);
  const [selectedGroup, setSelectedGroup] = useState<Scoped<IdentityNode> | null>(null);
  const [subjectKind, setSubjectKind] = useState("all");
  const [edgeFilter, setEdgeFilter] = useState<"all" | "subject" | "group">("all");
  const [failures, setFailures] = useState<Partial<Record<ReadName, { scope: string; value: Failure }>>>(
    {},
  );
  const [pages, setPages] = useState<Record<"snapshots" | "subjects" | "groups" | "edges", Page>>({
    snapshots: FIRST,
    subjects: FIRST,
    groups: FIRST,
    edges: FIRST,
  });
  const snapshotsQuery = useLatestQuery<Scoped<IdentitySnapshotList> | null>(null);
  const subjectsQuery = useLatestQuery<Scoped<IdentityNodePage> | null>(null);
  const groupsQuery = useLatestQuery<Scoped<IdentityNodePage> | null>(null);
  const edgesQuery = useLatestQuery<Scoped<IdentityEdgePage> | null>(null);
  const pathsQuery = useLatestQuery<Scoped<IdentityMembershipPaths> | null>(null);
  const explanationQuery = useLatestQuery<Scoped<IdentityResourceExplanation> | null>(null);
  const { reset: resetSnapshots } = snapshotsQuery,
    { reset: resetSubjects } = subjectsQuery,
    { reset: resetGroups } = groupsQuery;
  const { reset: resetEdges } = edgesQuery,
    { reset: resetPaths } = pathsQuery,
    { reset: resetExplanation } = explanationQuery;
  const { run: runSnapshots } = snapshotsQuery,
    { run: runSubjects } = subjectsQuery,
    { run: runGroups } = groupsQuery;
  const { run: runEdges } = edgesQuery,
    { run: runPaths } = pathsQuery,
    { run: runExplanation } = explanationQuery;
  const admitted = session.status === "authenticated" && withdrawn !== scope;
  const snapshot = admitted && selectedSnapshot?.scope === scope ? selectedSnapshot.value : null;
  const snapshotKey = snapshot ? `${snapshot.id}:${snapshot.digest || "unfinalized"}` : "";
  const subject =
    admitted && selectedSubject?.scope === scope && selectedSubject.key === snapshotKey
      ? selectedSubject.value
      : null;
  const group =
    admitted && selectedGroup?.scope === scope && selectedGroup.key === snapshotKey
      ? selectedGroup.value
      : null;
  const base = `/projects/${encodeURIComponent(projectId)}/runs/${encodeURIComponent(runId)}`;
  const snapshotScope = (value: IdentitySnapshot): IdentityReadScope => ({
    projectId,
    runId,
    snapshotId: value.id,
    digest: value.digest,
  });
  const selectionKey = (value: IdentitySnapshot) => `${value.id}:${value.digest || "unfinalized"}`;

  const resetDependent = useCallback(() => {
    resetSubjects(null);
    resetGroups(null);
    resetEdges(null);
    resetPaths(null);
    resetExplanation(null);
    setSelectedSnapshot(null);
    setSelectedSubject(null);
    setSelectedGroup(null);
    setSubjectKind("all");
    setEdgeFilter("all");
    setPages({ snapshots: FIRST, subjects: FIRST, groups: FIRST, edges: FIRST });
  }, [resetSubjects, resetGroups, resetEdges, resetPaths, resetExplanation]);
  const isCurrent = useCallback(
    (signal?: AbortSignal) =>
      mounted.current &&
      currentScope.current === scope &&
      !signal?.aborted &&
      authenticatedSessionIdentity()?.generation === generation,
    [scope, generation],
  );

  const perform = useCallback(
    async <T>(
      name: ReadName,
      run: Query<T>["run"],
      path: string,
      parse: (value: unknown) => T,
      key = "",
      snapshotMetadata?: (value: T) => IdentitySnapshot,
    ) => {
      if (!isCurrent() || denied.current === scope) return;
      const request = ++requestSequence.current;
      setFailures((value) => ({ ...value, [name]: undefined }));
      const result = await run(async (signal) => {
        try {
          const value = await apiFetch(path, { signal });
          if (!isCurrent(signal) || denied.current === scope)
            throw new DOMException("Superseded identity evidence", "AbortError");
          const parsed = parse(value);
          if (snapshotMetadata) {
            const incoming = snapshotMetadata(parsed);
            // This orders this view's requests, not server data versions.
            if (request >= metadataSequence.current) {
              metadataSequence.current = request;
              setSelectedSnapshot((current) =>
                current?.scope === scope &&
                current.value.id === incoming.id &&
                current.value.digest === incoming.digest
                  ? { ...current, value: incoming }
                  : current,
              );
            }
          }
          return { scope, key, value: parsed };
        } catch (error) {
          if (isCurrent(signal) && [401, 403, 404].includes(Number(statusOf(error)))) {
            denied.current = scope;
            setWithdrawn(scope);
            resetSnapshots(null);
            resetDependent();
            setFailures({});
            deniedCallback.current();
          }
          throw error;
        }
      }, "The stored identity evidence could not be loaded.");
      if (!isCurrent() || denied.current === scope || result.status !== "error") return;
      setFailures((value) => ({
        ...value,
        [name]: { scope, value: identityReadFailure(result.error) },
      }));
      if (
        ["IDENTITY_CURSOR_INVALID", "IDENTITY_EVIDENCE_CHANGED"].includes(String(codeOf(result.error)))
      ) {
        resetSnapshots(null);
        resetDependent();
      }
    },
    [scope, isCurrent, resetSnapshots, resetDependent],
  );

  const admitPage = useCallback(
    (name: ReadName, cursor: string | null, history: Array<string | null>) => {
      if (history.length <= 100 && (!cursor || !history.includes(cursor))) return true;
      setFailures((value) => ({
        ...value,
        [name]: {
          scope,
          value: {
            title: "Identity pagination stopped",
            tone: "warning",
            message:
              "The continuation repeated or reached the bounded page limit. Reload this evidence scope; no completeness is inferred.",
            reload: true,
          },
        },
      }));
      return false;
    },
    [scope],
  );

  const loadSnapshots = useCallback(
    async (cursor: string | null = null, history: Array<string | null> = []) => {
      if (!isCurrent() || !admitPage("snapshots", cursor, history)) return;
      denied.current = null;
      setWithdrawn(null);
      resetDependent();
      resetSnapshots(null);
      setFailures({});
      setPages((value) => ({ ...value, snapshots: { cursor, history } }));
      const params = new URLSearchParams({ limit: "50" });
      if (cursor) params.set("cursor", cursor);
      await perform("snapshots", runSnapshots, `${base}/identity-snapshots?${params}`, (value) =>
        identitySnapshots(value, { projectId, runId }),
      );
    },
    [
      isCurrent,
      admitPage,
      resetDependent,
      resetSnapshots,
      perform,
      runSnapshots,
      base,
      projectId,
      runId,
    ],
  );

  useLayoutEffect(() => {
    mounted.current = true;
    denied.current = null;
    setWithdrawn(null);
    resetSnapshots(null);
    resetDependent();
    setFailures({});
    return () => {
      mounted.current = false;
    };
  }, [scope, resetSnapshots, resetDependent]);
  useEffect(() => {
    if (session.status === "authenticated") void loadSnapshots();
  }, [loadSnapshots, session.status]);

  function loadSubjects(
    value: IdentitySnapshot,
    kind = subjectKind,
    cursor: string | null = null,
    history: Array<string | null> = [],
  ) {
    if (!admitPage("subjects", cursor, history)) return;
    resetSubjects(null);
    setPages((pages) => ({ ...pages, subjects: { cursor, history } }));
    const params = new URLSearchParams({ limit: "100" });
    if (kind !== "all") params.set("kind", kind);
    if (cursor) params.set("cursor", cursor);
    return perform(
      "subjects",
      runSubjects,
      `${base}/identity-snapshots/${encodeURIComponent(value.id)}/nodes?${params}`,
      (data) => identityNodes(data, snapshotScope(value), kind === "all" ? undefined : kind),
      `${selectionKey(value)}:${kind}`,
      (value) => value.snapshot,
    );
  }
  function chooseSnapshot(value: IdentitySnapshot | null) {
    resetDependent();
    setFailures({});
    if (!value || !admitted) return;
    setSelectedSnapshot({ scope, key: "", value });
    if (value.supported && value.digest) void loadSubjects(value, "all");
  }
  function chooseSubject(value: IdentityNode | null) {
    resetExplanation(null);
    resetPaths(null);
    resetEdges(null);
    setSelectedSubject(value && snapshot ? { scope, key: snapshotKey, value } : null);
    setFailures((value) => ({ ...value, explanation: undefined, paths: undefined, edges: undefined }));
  }
  function chooseGroup(value: IdentityNode | null) {
    resetPaths(null);
    resetEdges(null);
    setSelectedGroup(value && snapshot ? { scope, key: snapshotKey, value } : null);
    setFailures((value) => ({ ...value, paths: undefined, edges: undefined }));
  }
  function changeKind(kind: string) {
    if (!["all", "user", "group", "device", "application", "unknown"].includes(kind)) return;
    setSubjectKind(kind);
    if (snapshot) void loadSubjects(snapshot, kind);
  }
  function loadGroups(cursor: string | null = null, history: Array<string | null> = []) {
    if (!snapshot?.supported || !snapshot.digest || !admitPage("groups", cursor, history)) return;
    resetGroups(null);
    setPages((value) => ({ ...value, groups: { cursor, history } }));
    const params = new URLSearchParams({ limit: "100", kind: "group" });
    if (cursor) params.set("cursor", cursor);
    return perform(
      "groups",
      runGroups,
      `${base}/identity-snapshots/${encodeURIComponent(snapshot.id)}/nodes?${params}`,
      (value) => identityNodes(value, snapshotScope(snapshot), "group"),
      snapshotKey,
      (value) => value.snapshot,
    );
  }
  function explain() {
    if (!snapshot || !subject) return;
    resetExplanation(null);
    const params = new URLSearchParams({ snapshot_id: snapshot.id, subject_key: subject.identity_key });
    return perform(
      "explanation",
      runExplanation,
      `${base}/resources/${resourceId}/identity-explanation?${params}`,
      (value) => identityExplanation(value, snapshotScope(snapshot), subject.identity_key, resourceId),
      `${snapshotKey}:${subject.identity_key}`,
      (value) => value.snapshot,
    );
  }
  function inspectPaths() {
    if (!snapshot || !subject || !group) return;
    resetPaths(null);
    const params = new URLSearchParams({
      subject_key: subject.identity_key,
      group_key: group.identity_key,
    });
    return perform(
      "paths",
      runPaths,
      `${base}/identity-snapshots/${encodeURIComponent(snapshot.id)}/membership-paths?${params}`,
      (value) => identityPaths(value, snapshotScope(snapshot), subject.identity_key, group.identity_key),
      `${snapshotKey}:${subject.identity_key}:${group.identity_key}`,
      (value) => value.snapshot,
    );
  }
  function loadEdges(cursor: string | null = null, history: Array<string | null> = []) {
    if (
      !snapshot?.supported ||
      !snapshot.digest ||
      !admitPage("edges", cursor, history) ||
      (edgeFilter === "subject" && !subject) ||
      (edgeFilter === "group" && !group)
    )
      return;
    resetEdges(null);
    setPages((value) => ({ ...value, edges: { cursor, history } }));
    const params = new URLSearchParams({ limit: "100" });
    if (cursor) params.set("cursor", cursor);
    if (edgeFilter === "subject" && subject) params.set("member_key", subject.identity_key);
    if (edgeFilter === "group" && group) params.set("parent_key", group.identity_key);
    return perform(
      "edges",
      runEdges,
      `${base}/identity-snapshots/${encodeURIComponent(snapshot.id)}/edges?${params}`,
      (value) =>
        identityEdges(value, snapshotScope(snapshot), {
          memberKey: edgeFilter === "subject" ? subject?.identity_key : undefined,
          parentKey: edgeFilter === "group" ? group?.identity_key : undefined,
        }),
      `${snapshotKey}:${edgeFilter}:${subject?.identity_key || ""}:${group?.identity_key || ""}`,
      (value) => value.snapshot,
    );
  }
  function data<T>(query: Query<T>, key?: string): T | null {
    return admitted && query.data?.scope === scope && (key === undefined || query.data.key === key)
      ? query.data.value
      : null;
  }
  const visibleFailures = Object.fromEntries(
    Object.entries(failures)
      .filter(([, value]) => admitted && value?.scope === scope)
      .map(([name, value]) => [name, value!.value]),
  ) as Partial<Record<ReadName, Failure>>;
  return {
    admitted,
    withdrawn: withdrawn === scope,
    snapshot,
    subject,
    group,
    subjectKind,
    edgeFilter,
    pages,
    failures: visibleFailures,
    snapshots: data(snapshotsQuery),
    subjects: data(subjectsQuery, `${snapshotKey}:${subjectKind}`),
    groups: data(groupsQuery, snapshotKey),
    edges: data(
      edgesQuery,
      `${snapshotKey}:${edgeFilter}:${subject?.identity_key || ""}:${group?.identity_key || ""}`,
    ),
    paths: data(
      pathsQuery,
      `${snapshotKey}:${subject?.identity_key || ""}:${group?.identity_key || ""}`,
    ),
    explanation: data(explanationQuery, `${snapshotKey}:${subject?.identity_key || ""}`),
    loading: {
      snapshots: ["loading", "refreshing"].includes(snapshotsQuery.state.status),
      subjects: ["loading", "refreshing"].includes(subjectsQuery.state.status),
      groups: ["loading", "refreshing"].includes(groupsQuery.state.status),
      edges: ["loading", "refreshing"].includes(edgesQuery.state.status),
      paths: ["loading", "refreshing"].includes(pathsQuery.state.status),
      explanation: ["loading", "refreshing"].includes(explanationQuery.state.status),
    },
    reload: () => loadSnapshots(),
    loadSnapshots,
    loadSubjects: (cursor: string | null, history: Array<string | null>) =>
      snapshot && loadSubjects(snapshot, subjectKind, cursor, history),
    chooseSnapshot,
    chooseSubject,
    chooseGroup,
    changeKind,
    loadGroups,
    explain,
    inspectPaths,
    loadEdges,
    changeEdgeFilter: (filter: "all" | "subject" | "group") => {
      setEdgeFilter(filter);
      resetEdges(null);
      setFailures((value) => ({ ...value, edges: undefined }));
      setPages((value) => ({ ...value, edges: FIRST }));
    },
  };
}
