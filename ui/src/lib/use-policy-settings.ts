import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { apiFetch } from "@/lib/api";
import { authenticatedSessionIdentity } from "@/lib/auth";
import {
  POLICY_SUBJECT_ID,
  policyConfigurationResponse,
  policyHistoryResponse,
  policyOverrides,
  policyPreviewResponse,
  type PolicyConfiguration,
  type PolicyHistory,
  type PolicyOverride,
  type PolicyPreview,
  type PolicySetting,
  type PreviewSubject,
  type PolicySubjectOption,
} from "@/lib/policy-configuration";
import { useLatestQuery } from "@/lib/use-latest-query";
import { useProjectAdmin } from "@/lib/use-project-admin";
import {
  usePolicyPublication,
  type PolicyPublicationOperation,
  type PolicyPublicationOutcome,
} from "@/lib/policy-publication";

type Scoped<T> = { scope: string; value: T };
type Draft = {
  scope: string;
  revision: number;
  basePolicies: PolicySetting[];
  policies: PolicySetting[];
  note: string;
};
export type PolicyPublication =
  { kind: "publish"; policies: PolicyOverride[] } | { kind: "rollback"; revision: number };
function statusOf(error: unknown): number | null {
  return error && typeof error === "object" && "status" in error && typeof error.status === "number"
    ? error.status
    : null;
}
function clonePolicies(policies: PolicySetting[]): PolicySetting[] {
  return policies.map((policy) => ({ ...policy, thresholds: { ...policy.thresholds } }));
}

export function usePolicySettings(projectId: string | undefined) {
  const permission = useProjectAdmin(projectId);
  const publication = usePolicyPublication();
  const publicationRef = useRef(publication);
  publicationRef.current = publication;
  const scope = permission.key;
  const latestScope = useRef(scope);
  latestScope.current = scope;
  const mounted = useRef(true);
  const [withdrawn, setWithdrawn] = useState<string | null>(null);
  const deniedRef = useRef<string | null>(null);
  const admitted = !!projectId && permission.ready && withdrawn !== scope;
  const base = `/projects/${encodeURIComponent(projectId || "")}/policy-configuration`;
  const configurationQuery = useLatestQuery<Scoped<PolicyConfiguration> | null>(null);
  const historyQuery = useLatestQuery<Scoped<PolicyHistory> | null>(null);
  const previewQuery = useLatestQuery<Scoped<PolicyPreview> | null>(null);
  const optionsQuery = useLatestQuery<Scoped<PolicySubjectOption[]> | null>(null);
  const [draftState, setDraft] = useState<Draft | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [previous, setPrevious] = useState<Array<string | null>>([]);
  const [historyNonce, setHistoryNonce] = useState(0);
  const [headNonce, setHeadNonce] = useState(0);
  const [externalRefresh, setExternalRefresh] = useState(false);
  const [kind, setKind] = useState<PreviewSubject["kind"]>("run");
  const [subjectId, setSubjectId] = useState("");
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const [reloadRequired, setReloadRequired] = useState(false);
  const [mutating, setMutating] = useState(false);
  const mutation = useRef<(PolicyPublicationOperation & { scope: string }) | null>(null);
  const outcome = publication.outcome?.projectId === projectId ? publication.outcome : null;
  const observedOutcome = useRef(outcome?.sequence || 0);
  const handledOutcome = useRef(0);
  const previewPending = useRef<symbol | null>(null);
  const configuration = configurationQuery.data?.scope === scope ? configurationQuery.data.value : null;
  const draft = draftState?.scope === scope ? draftState : null;
  const policies = draft?.policies || configuration?.policies || [];
  const note = draft?.note || "";
  const overrides = draft ? policyOverrides(draft.basePolicies, policies) : [];
  const draftOutdated = !!draft && !!configuration && draft.revision !== configuration.revision;
  const valid = policies.every(
    (policy) =>
      policy.id !== "smb.write_observed" ||
      (Number.isInteger(policy.thresholds.minimum_allowed_capabilities) &&
        policy.thresholds.minimum_allowed_capabilities >= 1 &&
        policy.thresholds.minimum_allowed_capabilities <= 6),
  );
  const previewScope = `${scope}:${configuration?.revision}:${JSON.stringify(overrides)}:${kind}:${subjectId.trim()}`;
  const historyScope = `${scope}:${cursor || ""}:${historyNonce}`;
  const canWrite =
    admitted &&
    permission.admin &&
    !!configuration &&
    !!draft &&
    configurationQuery.state.status === "ready" &&
    !mutating &&
    !publication.busy &&
    !externalRefresh &&
    !draftOutdated &&
    !reloadRequired;

  const withdrawAdmission = useCallback(
    (caught: unknown, signal?: AbortSignal) => {
      if (
        ![401, 403, 404].includes(statusOf(caught) || 0) ||
        signal?.aborted ||
        !mounted.current ||
        latestScope.current !== scope ||
        authenticatedSessionIdentity()?.generation !== permission.generation
      )
        return;
      deniedRef.current = scope;
      setWithdrawn(scope);
      configurationQuery.reset(null);
      historyQuery.reset(null);
      previewQuery.reset(null);
      optionsQuery.reset(null);
      setDraft(null);
      setSubjectId("");
      setPreviewError(null);
      setError(null);
      setInfo(null);
    },
    [
      scope,
      permission.generation,
      configurationQuery.reset,
      historyQuery.reset,
      previewQuery.reset,
      optionsQuery.reset,
    ],
  );
  const privateRead = useCallback(
    async (path: string, signal: AbortSignal) => {
      try {
        return await apiFetch(path, { signal });
      } catch (caught) {
        withdrawAdmission(caught, signal);
        throw caught;
      }
    },
    [withdrawAdmission],
  );
  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  useEffect(() => {
    setDraft(null);
    setCursor(null);
    setPrevious([]);
    setSubjectId("");
    setPreviewError(null);
    setReloadRequired(false);
    setError(null);
    setInfo(null);
    previewQuery.reset(null);
    optionsQuery.reset(null);
  }, [scope]);
  useEffect(() => {
    const controller = new AbortController();
    if (admitted)
      void configurationQuery.run(
        async (signal) => ({
          scope,
          value: policyConfigurationResponse(await privateRead(base, signal)),
        }),
        "Policy settings could not be loaded.",
        controller.signal,
      );
    else configurationQuery.reset(null);
    return () => controller.abort();
  }, [scope, admitted, base, privateRead, headNonce, configurationQuery.run]);
  useEffect(() => {
    const controller = new AbortController();
    if (admitted) {
      const params = new URLSearchParams({ limit: "50" });
      if (cursor) params.set("cursor", cursor);
      void historyQuery.run(
        async (signal) => ({
          scope: historyScope,
          value: policyHistoryResponse(await privateRead(`${base}/history?${params}`, signal)),
        }),
        "Policy history could not be loaded.",
        controller.signal,
      );
    } else historyQuery.reset(null);
    return () => controller.abort();
  }, [admitted, scope, historyScope, base, cursor, privateRead, historyQuery.run]);
  useEffect(() => {
    if (configuration && configurationQuery.state.status === "ready")
      setDraft((current) => {
        const dirty =
          current?.scope === scope &&
          (current.note.length > 0 ||
            policyOverrides(current.basePolicies, current.policies).length > 0);
        return current?.scope === scope && (dirty || current.revision === configuration.revision)
          ? current
          : {
              scope,
              revision: configuration.revision,
              basePolicies: clonePolicies(configuration.policies),
              policies: clonePolicies(configuration.policies),
              note: "",
            };
      });
    if (configuration && configurationQuery.state.status === "ready") setExternalRefresh(false);
  }, [configuration, configurationQuery.state.status, scope]);
  useEffect(() => {
    if (!outcome || observedOutcome.current === outcome.sequence) return;
    observedOutcome.current = outcome.sequence;
    if (handledOutcome.current === outcome.sequence) return;
    if (outcome.status === "denied") {
      withdrawAdmission({ status: 403 });
      return;
    }
    configurationQuery.reset(null);
    historyQuery.reset(null);
    previewQuery.reset(null);
    setExternalRefresh(true);
    setHeadNonce((value) => value + 1);
    setCursor(null);
    setPrevious([]);
    setHistoryNonce((value) => value + 1);
    if (outcome.status === "uncertain" || outcome.status === "rejected") {
      setReloadRequired(true);
      setError(
        `${outcome.status === "uncertain" ? "A prior policy publication outcome is uncertain." : "A prior policy publication was rejected."} Current configuration and history are being read again. Review them and explicitly reload before another publication; the operation was not replayed.`,
      );
    } else
      setInfo(
        "A prior policy publication completed after navigation. Current configuration and history are being read again. Any unpublished draft is retained for review; the operation was not replayed.",
      );
  }, [
    outcome?.sequence,
    scope,
    withdrawAdmission,
    configurationQuery.reset,
    historyQuery.reset,
    previewQuery.reset,
  ]);
  useEffect(() => {
    previewQuery.cancel();
    previewPending.current = null;
    setPreviewError(null);
  }, [previewScope]);

  function current(requestedScope: string, generation: number) {
    return (
      mounted.current &&
      latestScope.current === requestedScope &&
      deniedRef.current !== requestedScope &&
      authenticatedSessionIdentity()?.generation === generation
    );
  }
  function reload() {
    configurationQuery.reset(null);
    historyQuery.reset(null);
    previewQuery.reset(null);
    optionsQuery.reset(null);
    setDraft(null);
    setCursor(null);
    setPrevious([]);
    setError(null);
    setInfo(null);
    setReloadRequired(false);
    setExternalRefresh(false);
    permission.retry();
  }
  function reconcile(message: string) {
    setError(message);
    setInfo(null);
    setReloadRequired(true);
    configurationQuery.reset(null);
    previewQuery.reset(null);
  }
  async function publish(intent: PolicyPublication) {
    if (!canWrite || !configuration || mutation.current || deniedRef.current === scope || !valid) return;
    const coordinated = publicationRef.current.begin(projectId || "", permission.generation);
    if (!coordinated) return;
    const operation = { ...coordinated, scope };
    mutation.current = operation;
    setMutating(true);
    configurationQuery.cancel();
    historyQuery.cancel();
    previewQuery.cancel();
    optionsQuery.cancel();
    setError(null);
    setInfo(null);
    let outcomeStatus: PolicyPublicationOutcome["status"] = "uncertain";
    let handledHere = false;
    try {
      const response = await apiFetch(intent.kind === "publish" ? base : `${base}/rollback`, {
        method: intent.kind === "publish" ? "PUT" : "POST",
        body: JSON.stringify({
          expected_revision: configuration.revision,
          note,
          ...(intent.kind === "publish"
            ? { policies: intent.policies }
            : { target_revision: intent.revision }),
        }),
      });
      const next = policyConfigurationResponse(response);
      if (next.revision !== configuration.revision + 1)
        throw new Error("Unexpected configuration revision");
      outcomeStatus = "confirmed";
      if (!current(operation.scope, operation.generation)) return;
      handledHere = true;
      handledOutcome.current = coordinated.sequence;
      await configurationQuery.run(async () => ({ scope, value: next }));
      setDraft({
        scope,
        revision: next.revision,
        basePolicies: clonePolicies(next.policies),
        policies: clonePolicies(next.policies),
        note: "",
      });
      setInfo(
        `Policy configuration revision ${next.revision} published. Future jobs use their frozen configuration; existing occurrences were not rewritten.`,
      );
      setCursor(null);
      setPrevious([]);
      setHistoryNonce((value) => value + 1);
    } catch (caught) {
      const status = statusOf(caught);
      if ([401, 403, 404].includes(status || 0)) outcomeStatus = "denied";
      else if (status && status < 500 && status !== 408) outcomeStatus = "rejected";
      withdrawAdmission(caught);
      if (!current(operation.scope, operation.generation)) return;
      handledHere = true;
      handledOutcome.current = coordinated.sequence;
      if (status === 409)
        reconcile(
          "The configuration changed before publication. Reload current settings and review the new revision; no automatic retry was made.",
        );
      else if (!status || status >= 500 || status === 408)
        reconcile(
          "The publication outcome could not be confirmed. The server may have applied the change. Reload configuration and history before deciding whether another publication is needed; no automatic retry was made.",
        );
      else
        setError(
          caught instanceof Error
            ? caught.message
            : "Policy publication was rejected. Review the draft before trying again.",
        );
    } finally {
      publicationRef.current.complete(coordinated, outcomeStatus, !handledHere);
      if (mutation.current === operation) {
        mutation.current = null;
        if (mounted.current) setMutating(false);
      }
    }
  }
  function rebaseDraft() {
    if (
      !configuration ||
      !draft ||
      !permission.admin ||
      publication.busy ||
      mutating ||
      reloadRequired ||
      configurationQuery.state.status !== "ready"
    )
      return;
    const rebased = clonePolicies(configuration.policies).map((policy) => {
      const patch = overrides.find((entry) => entry.id === policy.id);
      return patch
        ? {
            ...policy,
            ...patch,
            thresholds: patch.thresholds ? { ...patch.thresholds } : policy.thresholds,
          }
        : policy;
    });
    setDraft({
      scope,
      revision: configuration.revision,
      basePolicies: clonePolicies(configuration.policies),
      policies: rebased,
      note,
    });
    previewQuery.reset(null);
    setInfo(
      "The retained partial draft was reviewed against the current revision. Preview and review publication again; no configuration was published.",
    );
  }
  async function preview() {
    if (!canWrite || !configuration || !valid || previewPending.current) return;
    const id = subjectId.trim();
    if (!POLICY_SUBJECT_ID.test(id)) {
      setPreviewError("Enter the UUID of one complete retained run or comparison.");
      return;
    }
    const request = Symbol();
    previewPending.current = request;
    setPreviewError(null);
    try {
      const result = await previewQuery.run(async (signal) => {
        let response: unknown;
        try {
          response = await apiFetch(`${base}/preview`, {
            method: "POST",
            signal,
            body: JSON.stringify({ subject: { kind, id }, policies: overrides, limit: 200 }),
          });
        } catch (caught) {
          if (statusOf(caught) !== 404) withdrawAdmission(caught, signal);
          throw caught;
        }
        const value = policyPreviewResponse(response);
        if (value.subject.kind !== kind || value.subject.id.toLowerCase() !== id.toLowerCase())
          throw new Error("The preview response did not match the reviewed snapshot.");
        if (value.base_revision !== configuration.revision) {
          const changed = new Error(
            "Preview used a different configuration revision. Reload current settings and review the draft before previewing or publishing.",
          );
          changed.name = "PolicyPreviewRevisionChanged";
          throw changed;
        }
        return { scope: previewScope, value };
      }, "The retained-evidence preview could not be loaded.");
      if (result.status === "error" && current(scope, permission.generation)) {
        if (result.error.name === "PolicyPreviewRevisionChanged") reconcile(result.error.message);
        else setPreviewError(result.error.message);
      }
    } finally {
      if (previewPending.current === request) previewPending.current = null;
    }
  }
  async function loadOptions() {
    if (
      !canWrite ||
      optionsQuery.state.status === "loading" ||
      optionsQuery.state.status === "refreshing"
    )
      return;
    const optionScope = `${scope}:${kind}`;
    await optionsQuery.run(async (signal) => {
      const path =
        kind === "run"
          ? `/projects/${encodeURIComponent(projectId || "")}/runs?status=complete&limit=50`
          : `/projects/${encodeURIComponent(projectId || "")}/comparisons?state=complete&limit=50`;
      const response = await privateRead(path, signal);
      if (!response || !Array.isArray(response.items) || response.items.length > 50)
        throw new Error("Complete snapshots returned an invalid response.");
      const options = response.items.map((row: Record<string, unknown>) => {
        if (
          !row ||
          typeof row.id !== "string" ||
          !POLICY_SUBJECT_ID.test(row.id) ||
          row[kind === "run" ? "status" : "state"] !== "complete"
        )
          throw new Error("Complete snapshots returned an invalid response.");
        const name = kind === "run" ? row.name : "Complete comparison";
        return {
          id: row.id,
          label: typeof name === "string" && name ? name.slice(0, 200) : "Complete run",
        };
      });
      return { scope: optionScope, value: options };
    }, "Complete retained snapshots could not be loaded.");
  }
  return {
    permission,
    admissionWithdrawn: withdrawn === scope,
    admitted,
    configuration,
    configurationState: configurationQuery.state,
    policies,
    note,
    changed: overrides.length > 0,
    overrides,
    valid,
    canWrite,
    mutating: mutating || publication.busy,
    draftOutdated,
    draftRevision: draft?.revision ?? null,
    rebaseDraft,
    canRebase:
      !!configuration &&
      draftOutdated &&
      permission.admin &&
      !publication.busy &&
      !mutating &&
      !reloadRequired &&
      configurationQuery.state.status === "ready",
    reloadRequired,
    error,
    info,
    setPolicies: (policies: PolicySetting[]) =>
      setDraft((current) => (current?.scope === scope ? { ...current, policies } : current)),
    setNote: (note: string) =>
      setDraft((current) => (current?.scope === scope ? { ...current, note } : current)),
    reload,
    publish,
    preview,
    kind,
    subjectId,
    previewError,
    previewState: previewQuery.state,
    previewResult: previewQuery.data?.scope === previewScope ? previewQuery.data.value : null,
    setKind: (next: PreviewSubject["kind"]) => {
      optionsQuery.reset(null);
      setKind(next);
      setSubjectId("");
    },
    setSubjectId,
    loadOptions,
    options: optionsQuery.data?.scope === `${scope}:${kind}` ? optionsQuery.data.value : null,
    optionsState: optionsQuery.state,
    history: historyQuery.data?.scope === historyScope ? historyQuery.data.value : null,
    historyState: historyQuery.state,
    historyPage: previous.length + 1,
    hasPrevious: previous.length > 0,
    previousHistory: () => {
      setCursor(previous.at(-1) || null);
      setPrevious((value) => value.slice(0, -1));
    },
    nextHistory: () => {
      const next =
        historyQuery.data?.scope === historyScope ? historyQuery.data.value.next_cursor : null;
      if (next) {
        setPrevious((value) => [...value, cursor]);
        setCursor(next);
      }
    },
    reloadHistory: () => {
      setCursor(null);
      setPrevious([]);
      setHistoryNonce((value) => value + 1);
    },
  };
}
