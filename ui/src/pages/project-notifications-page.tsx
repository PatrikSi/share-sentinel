import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";

import { Dialog } from "@/components/dialog";
import { NotificationDeliveryHistory } from "@/components/notification-delivery-history";
import { NotificationDestinationEditor } from "@/components/notification-destination-editor";
import { StatePanel } from "@/components/state-panel";
import { StatusBanner } from "@/components/status-banner";
import { apiFetch } from "@/lib/api";
import { authenticatedSessionIdentity } from "@/lib/auth";
import { useDashboardWorkspace } from "@/lib/dashboard-workspace";
import { useNotificationDisclosure, type NotificationOperation } from "@/lib/notification-disclosure";
import {
  deliveriesResponse,
  destinationResponse,
  destinationsResponse,
  mutationFailure,
  notificationTime,
  oneTimeSigningSecret,
  redriveResponse,
  statusResponse,
  type DeliveryPage,
  type DeliveryState,
  type NotificationDelivery,
  type NotificationDestination,
  type NotificationStatus,
} from "@/lib/notifications";
import { useLatestQuery } from "@/lib/use-latest-query";
import { useProjectAdmin } from "@/lib/use-project-admin";
import { useSettledPolling } from "@/lib/use-settled-polling";

type Scoped<T> = { scope: string; value: T };
type DestinationIntent = {
  kind: "destination";
  destination: NotificationDestination;
  patch: {
    label?: string;
    target?: string;
    enabled?: boolean;
    rotate_secret?: boolean;
  };
};
type Intent = DestinationIntent | { kind: "redrive"; delivery: NotificationDelivery };

function NotificationAccessState({ children }: { children: ReactNode }) {
  return (
    <section className="workspace">
      <header className="workspace-header">
        <h1 className="text-2xl font-semibold">Notifications</h1>
      </header>
      <div className="workspace-section">{children}</div>
    </section>
  );
}

export function ProjectNotificationsPage() {
  const { projectId } = useParams<{ projectId: string }>();
  const { selectedProjectName } = useDashboardWorkspace();
  const permission = useProjectAdmin(projectId);
  const disclosure = useNotificationDisclosure();
  const disclosureRef = useRef(disclosure);
  disclosureRef.current = disclosure;
  const [withdrawnKey, setWithdrawnKey] = useState<string | null>(null);
  const withdrawnAdmission = useRef<string | null>(null);
  const identityScope = `${projectId || ""}:${permission.generation}`;
  const recoveryRevision =
    disclosure.recovery && disclosure.recovery.projectId === projectId
      ? disclosure.recovery.revision
      : 0;
  const scope = `${projectId || ""}:${permission.key}:${recoveryRevision}`;
  const base = `/projects/${encodeURIComponent(projectId || "")}/notifications`;
  const admissionWithdrawn = withdrawnKey === permission.key;
  const allowed = permission.ready && permission.admin && !admissionWithdrawn;
  const statusQuery = useLatestQuery<Scoped<NotificationStatus> | null>(null);
  const destinationQuery = useLatestQuery<Scoped<NotificationDestination[]> | null>(null);
  const historyQuery = useLatestQuery<Scoped<DeliveryPage> | null>(null);
  const [filter, setFilter] = useState<DeliveryState | "">("");
  const [cursor, setCursor] = useState<string | null>(null);
  const [previousCursors, setPreviousCursors] = useState<Array<string | null>>([]);
  const [readNonce, setReadNonce] = useState(0);
  const [historyNonce, setHistoryNonce] = useState(0);
  const [polledWork, setPolledWork] = useState({ scope: "", active: false });
  const [editor, setEditor] = useState<NotificationDestination | "new" | null>(null);
  const [intent, setIntent] = useState<Intent | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  const [reconcileRequired, setReconcileRequired] = useState(false);
  const mounted = useRef(true);
  const latestScope = useRef(scope);
  latestScope.current = scope;
  const viewRevision = useRef({ identityScope, revision: 0 });
  if (viewRevision.current.identityScope !== identityScope)
    viewRevision.current = {
      identityScope,
      revision: viewRevision.current.revision + 1,
    };
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const historyScope = `${scope}:${filter}:${cursor || ""}:${historyNonce}`;

  const withdrawAdmission = useCallback(
    (caught: unknown, signal?: AbortSignal) => {
      const status = caught && typeof caught === "object" && "status" in caught ? caught.status : null;
      if (
        ![401, 403, 404].includes(status as number) ||
        signal?.aborted ||
        !mounted.current ||
        latestScope.current !== scope ||
        authenticatedSessionIdentity()?.generation !== permission.generation
      )
        return;
      withdrawnAdmission.current = permission.key;
      setWithdrawnKey(permission.key);
      statusQuery.reset(null);
      destinationQuery.reset(null);
      historyQuery.reset(null);
      setEditor(null);
      setIntent(null);
      setInfo(null);
      setError(null);
      setPolledWork({ scope: "", active: false });
      disclosureRef.current.withdraw(projectId || "", permission.generation);
    },
    [
      scope,
      projectId,
      permission.key,
      permission.generation,
      statusQuery.reset,
      destinationQuery.reset,
      historyQuery.reset,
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

  const loadConfiguration = useCallback(
    async (signal?: AbortSignal) => {
      if (!allowed || !projectId || signal?.aborted) return [];
      return Promise.all([
        statusQuery.run(
          async (requestSignal) => ({
            scope,
            value: statusResponse(await privateRead(`${base}/status`, requestSignal)),
          }),
          "Notification health could not be loaded.",
          signal,
        ),
        destinationQuery.run(
          async (requestSignal) => ({
            scope,
            value: destinationsResponse(await privateRead(`${base}/destinations`, requestSignal)),
          }),
          "Destinations could not be loaded.",
          signal,
        ),
      ]);
    },
    [allowed, projectId, scope, base, privateRead, statusQuery.run, destinationQuery.run],
  );
  const loadHistory = useCallback(
    async (signal?: AbortSignal) => {
      if (!allowed || !projectId || signal?.aborted) return;
      const params = new URLSearchParams({ limit: "50" });
      if (filter) params.set("state", filter);
      if (cursor) params.set("cursor", cursor);
      return historyQuery.run(
        async (requestSignal) => ({
          scope: historyScope,
          value: deliveriesResponse(await privateRead(`${base}/deliveries?${params}`, requestSignal)),
        }),
        "Delivery history could not be loaded.",
        signal,
      );
    },
    [allowed, projectId, scope, base, filter, cursor, historyScope, privateRead, historyQuery.run],
  );
  const refreshAll = useCallback(
    async (signal?: AbortSignal) => {
      const [configuration, history] = await Promise.all([
        loadConfiguration(signal),
        loadHistory(signal),
      ]);
      const failure = [...configuration, ...(history ? [history] : [])].find(
        (result) => result.status === "error",
      );
      if (failure?.status === "error") throw failure.error;
    },
    [loadConfiguration, loadHistory],
  );
  useEffect(() => {
    const controller = new AbortController();
    if (allowed) void loadConfiguration(controller.signal);
    else {
      statusQuery.reset(null);
      destinationQuery.reset(null);
    }
    return () => controller.abort();
  }, [loadConfiguration, allowed, readNonce]);
  useEffect(() => {
    const controller = new AbortController();
    if (allowed) void loadHistory(controller.signal);
    else historyQuery.reset(null);
    return () => controller.abort();
  }, [loadHistory, allowed, historyNonce]);
  useEffect(() => {
    setEditor(null);
    setIntent(null);
    setError(null);
    setInfo(null);
    setReconcileRequired(false);
    setCursor(null);
    setPreviousCursors([]);
  }, [identityScope]);

  const status = statusQuery.data?.scope === scope ? statusQuery.data.value : null;
  const destinations = destinationQuery.data?.scope === scope ? destinationQuery.data.value : null;
  const history = historyQuery.data?.scope === historyScope ? historyQuery.data.value : null;
  const ready =
    !!status &&
    !!destinations &&
    !!history &&
    statusQuery.state.status === "ready" &&
    destinationQuery.state.status === "ready" &&
    historyQuery.state.status === "ready";
  const canWrite = allowed && ready && !reconcileRequired && !disclosure.busy;
  useEffect(() => {
    if (!ready) return;
    if (reconcileRequired) {
      setError(null);
      setInfo(
        "Current configuration and delivery history reloaded. Review current revisions; explicitly rotate any webhook signing secret that was not saved.",
      );
    }
    setReconcileRequired(false);
    setPolledWork({
      scope: historyScope,
      active:
        !!status &&
        ["pending", "leased", "retry"].some(
          (state) => (status.delivery_counts[state as DeliveryState] || 0) > 0,
        ),
    });
  }, [ready, historyScope, reconcileRequired, status]);
  useSettledPolling({
    enabled:
      allowed &&
      polledWork.active &&
      polledWork.scope === historyScope &&
      !disclosure.busy &&
      !reconcileRequired &&
      !intent,
    scope: historyScope,
    intervalMs: 15_000,
    run: refreshAll,
  });

  function currentView(operation: NotificationOperation, requestedScope: string, requestedView: number) {
    const identity = authenticatedSessionIdentity();
    return (
      mounted.current &&
      latestScope.current === requestedScope &&
      withdrawnAdmission.current !== permission.key &&
      viewRevision.current.revision === requestedView &&
      identity?.subjectId === operation.subjectId &&
      identity.generation === operation.generation
    );
  }
  function requireReconciliation(message: string) {
    setError(message);
    setReconcileRequired(true);
    statusQuery.reset(null);
    destinationQuery.reset(null);
    historyQuery.reset(null);
  }
  function reload() {
    setEditor(null);
    setIntent(null);
    setCursor(null);
    setPreviousCursors([]);
    permission.retry();
    setReadNonce((value) => value + 1);
    setHistoryNonce((value) => value + 1);
  }
  async function mutate(request: {
    path: string;
    method: "POST" | "PATCH";
    body: Record<string, unknown>;
    destinationId?: string;
    deliveryId?: string;
    expectsSecret?: boolean;
    success: string;
  }) {
    if (!canWrite || !projectId || withdrawnAdmission.current === permission.key) return;
    const operation = disclosure.begin(projectId, permission.generation);
    if (!operation) return;
    const requestedScope = scope;
    const requestedView = viewRevision.current.revision;
    setIntent(null);
    setError(null);
    setInfo(null);
    statusQuery.cancel();
    destinationQuery.cancel();
    historyQuery.cancel();
    try {
      const value = await apiFetch(request.path, {
        method: request.method,
        body: JSON.stringify(request.body),
      });
      const destination = request.deliveryId ? null : destinationResponse(value);
      if (request.deliveryId) redriveResponse(value, request.deliveryId);
      if (request.destinationId && destination?.id !== request.destinationId)
        throw new Error("The destination response did not match the reviewed target.");
      if (request.expectsSecret) {
        if (!destination || destination.kind !== "webhook")
          throw new Error("The signing-secret response did not match a webhook destination.");
        const secret = oneTimeSigningSecret(value);
        disclosure.disclose(operation, {
          projectName: selectedProjectName || "Project",
          destinationId: destination.id,
          destinationLabel: destination.label,
          secret,
        });
      }
      if (!currentView(operation, requestedScope, requestedView)) {
        disclosure.invalidateProject(operation);
        return;
      }
      setEditor(null);
      setInfo(request.success);
      try {
        await refreshAll();
      } catch {
        if (currentView(operation, requestedScope, requestedView))
          requireReconciliation(
            "The change was confirmed, but the refreshed configuration or history is unavailable. Reload before making another change.",
          );
      }
    } catch (caught) {
      withdrawAdmission(caught);
      const failure = mutationFailure(caught, request.expectsSecret);
      if (currentView(operation, requestedScope, requestedView)) {
        if (failure.reload) requireReconciliation(failure.message);
        else setError(failure.message);
      } else {
        disclosure.recover(
          operation,
          "A notification change could not be confirmed after navigation. Reload this project's destinations and history. If a webhook signing secret was not saved, explicitly rotate it; do not repeat creation or redrive automatically.",
        );
      }
    } finally {
      disclosure.finish(operation);
    }
  }

  if (!projectId)
    return (
      <NotificationAccessState>
        <StatePanel
          description="Select a project before managing notifications."
          title="Project required"
          tone="warning"
        />
      </NotificationAccessState>
    );
  if (!permission.ready || admissionWithdrawn)
    return (
      <NotificationAccessState>
        <StatePanel
          actions={
            permission.error || admissionWithdrawn ? (
              <button className="inventory-button-primary" onClick={permission.retry} type="button">
                Retry notification permissions
              </button>
            ) : null
          }
          description={
            admissionWithdrawn
              ? "Project access changed or this project is unavailable. Private notification data was cleared. Check current permissions before retrying."
              : permission.error || "Checking current project administrator access."
          }
          title={
            permission.error || admissionWithdrawn
              ? "Notification permissions unavailable"
              : "Checking notification permissions"
          }
          tone={permission.error || admissionWithdrawn ? "error" : "neutral"}
        />
      </NotificationAccessState>
    );
  if (!permission.admin)
    return (
      <NotificationAccessState>
        <StatePanel
          description="A project administrator signed in through a user session can configure destinations and review delivery recovery."
          title="Project administrator required"
          tone="warning"
        />
      </NotificationAccessState>
    );
  const editing = editor && editor !== "new" ? editor : null;
  const editorStale =
    !!editing && destinations?.find((row) => row.id === editing.id)?.revision !== editing.revision;
  const intentCurrent =
    intent?.kind === "destination"
      ? destinations?.some(
          (row) => row.id === intent.destination.id && row.revision === intent.destination.revision,
        )
      : intent?.kind === "redrive"
        ? history?.items.some(
            (row) =>
              row.id === intent.delivery.id &&
              row.revision === intent.delivery.revision &&
              row.state === "dead",
          )
        : false;
  return (
    <section className="workspace min-w-0">
      <header className="workspace-header">
        <div>
          <p className="text-xs font-semibold uppercase tracking-wide text-muted">
            Project administration
          </p>
          <h1 className="mt-1 text-2xl font-semibold">Notifications</h1>
          <p className="mt-1 text-sm text-muted [overflow-wrap:anywhere]">
            {selectedProjectName || "Project"} · Destinations, dispatcher health and accountable delivery
            recovery.
          </p>
        </div>
      </header>
      <div className="workspace-section space-y-4 min-w-0">
        <div className="flex flex-wrap gap-2">
          <button
            className="inventory-toolbar-button"
            disabled={disclosure.busy}
            onClick={reload}
            type="button"
          >
            Reload current configuration and history
          </button>
          {disclosure.busy ? (
            <p className="text-sm text-muted" role="status">
              A notification change or secret handoff is pending. Further notification writes are paused.
            </p>
          ) : null}
        </div>
        {error ? (
          <StatusBanner
            title={
              reconcileRequired ? "Reload required before further changes" : "Notification change failed"
            }
            tone="error"
          >
            {error}
          </StatusBanner>
        ) : null}
        {info ? <StatusBanner tone="success">{info}</StatusBanner> : null}
        {status ? (
          <section aria-label="Notification health" className="workspace-card space-y-2">
            <h2 className="text-lg font-semibold">Delivery health</h2>
            <p className="text-sm">
              Encryption:{" "}
              {status.encryption_configured ? "Configured" : "Operator configuration required"} ·
              Webhooks: {status.webhook_configured ? "Approved hosts configured" : "Not configured"} ·
              Email: {status.email_configured ? "Configured" : "Not configured"}
            </p>
            <p
              className={`text-sm font-semibold ${status.dispatcher_healthy ? "text-emerald-800 dark:text-emerald-200" : "text-amber-800 dark:text-amber-200"}`}
            >
              Dispatcher: {status.dispatcher_healthy ? "Heartbeat current" : "No current heartbeat"}
            </p>
            <p className="text-sm text-muted">
              Last heartbeat: {notificationTime(status.dispatcher_last_seen_at)}. Status last checked:{" "}
              {notificationTime(statusQuery.state.lastConfirmedAt)}. History retained for{" "}
              {status.history_days} days; events older than {status.max_event_age_days} days cannot be
              sent or redriven.
            </p>
            <p className="text-sm text-muted">
              At least once: an acknowledgement can be lost after the recipient acts. Delivered email
              means SMTP submission, not confirmed inbox arrival.
            </p>
            <p className="text-sm">
              {["pending", "leased", "retry", "delivered", "dead", "cancelled"]
                .map((state) => `${state}: ${status.delivery_counts[state as DeliveryState] || 0}`)
                .join(" · ")}
            </p>
          </section>
        ) : (
          <StatePanel
            description={
              statusQuery.state.error ||
              (reconcileRequired
                ? "Reload current configuration and history to reconcile the server state."
                : "Fetching configuration and dispatcher health; unknown health is not healthy.")
            }
            title={
              statusQuery.state.error
                ? "Notification health unavailable"
                : reconcileRequired
                  ? "Notification health needs reload"
                  : "Loading notification health"
            }
            tone={statusQuery.state.error ? "error" : "neutral"}
          />
        )}
        {statusQuery.state.status === "stale" ? (
          <StatusBanner tone="warning">
            Health is stale: {statusQuery.state.error}. Reload before making changes.
          </StatusBanner>
        ) : null}
        <section aria-label="Notification destinations" className="workspace-card space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h2 className="text-lg font-semibold">Destinations</h2>
            <button
              className="inventory-button-primary"
              disabled={!canWrite || (destinations?.length || 0) >= 20}
              onClick={() => setEditor("new")}
              type="button"
            >
              Add destination
            </button>
          </div>
          <p className="text-sm text-muted">
            {destinations
              ? `${destinations.length} / 20 destinations.`
              : reconcileRequired
                ? "Reload destination configuration before making changes."
                : "Loading destination configuration."}{" "}
            Full URL paths and recipient names remain hidden. Configuration changes cancel queued/retry
            work; in-flight sends cannot be recalled.
          </p>
          {destinationQuery.state.error ? (
            <StatusBanner tone="error">{destinationQuery.state.error}</StatusBanner>
          ) : null}
          {destinations?.length ? (
            <ul className="grid gap-3 lg:grid-cols-2">
              {destinations.map((destination) => (
                <li className="min-w-0 space-y-2 rounded-md border p-3" key={destination.id}>
                  <h3 className="break-words font-semibold">{destination.label}</h3>
                  <p className="text-sm">
                    {destination.kind} · <span className="break-all">{destination.target_hint}</span> ·{" "}
                    {destination.enabled ? "Enabled" : "Disabled"} · revision {destination.revision}
                  </p>
                  <div className="flex flex-wrap gap-2">
                    <button
                      className="inventory-toolbar-button"
                      disabled={!canWrite}
                      onClick={() => setEditor(destination)}
                      type="button"
                    >
                      Edit {destination.label}
                    </button>
                    <button
                      className="inventory-toolbar-button"
                      disabled={!canWrite}
                      onClick={() =>
                        setIntent({
                          kind: "destination",
                          destination,
                          patch: { enabled: !destination.enabled },
                        })
                      }
                      type="button"
                    >
                      {destination.enabled ? "Disable" : "Enable"} {destination.label}
                    </button>
                    {destination.kind === "webhook" ? (
                      <button
                        className="inventory-toolbar-button"
                        disabled={!canWrite || !status?.encryption_configured}
                        onClick={() =>
                          setIntent({
                            kind: "destination",
                            destination,
                            patch: { rotate_secret: true },
                          })
                        }
                        type="button"
                      >
                        Rotate signing secret for {destination.label}
                      </button>
                    ) : null}
                  </div>
                </li>
              ))}
            </ul>
          ) : destinations ? (
            <p className="text-sm text-muted">
              No destinations configured. Notifications will not be sent until an approved destination is
              added and the dispatcher is available.
            </p>
          ) : null}
        </section>
        {editor && status ? (
          <NotificationDestinationEditor
            destination={editing}
            disabled={!canWrite}
            key={editing ? `${editing.id}:${editing.revision}` : `new:${scope}`}
            onCancel={() => setEditor(null)}
            onSave={(value) => {
              if (editing)
                setIntent({
                  kind: "destination",
                  destination: editing,
                  patch: {
                    ...(value.label !== editing.label ? { label: value.label } : {}),
                    ...(value.target ? { target: value.target } : {}),
                  },
                });
              else
                void mutate({
                  path: `${base}/destinations`,
                  method: "POST",
                  body: value,
                  expectsSecret: value.kind === "webhook",
                  success: "Destination created. Only future events are eligible for delivery.",
                });
            }}
            stale={editorStale}
            status={status}
          />
        ) : null}
        <NotificationDeliveryHistory
          canPrevious={previousCursors.length > 0}
          disabled={!canWrite}
          error={historyQuery.state.error}
          filter={filter}
          loading={historyQuery.state.status === "loading" || historyQuery.state.status === "refreshing"}
          onFilter={(next) => {
            setFilter(next);
            setCursor(null);
            setPreviousCursors([]);
            setIntent(null);
          }}
          onNext={() => {
            if (history?.next_cursor) {
              setPreviousCursors((value) => [...value, cursor]);
              setCursor(history.next_cursor);
            }
          }}
          onPrevious={() => {
            setCursor(previousCursors.at(-1) || null);
            setPreviousCursors((value) => value.slice(0, -1));
          }}
          onRedrive={(delivery) => setIntent({ kind: "redrive", delivery })}
          onReload={() => {
            setCursor(null);
            setPreviousCursors([]);
            setHistoryNonce((value) => value + 1);
          }}
          page={history}
          pageNumber={previousCursors.length + 1}
        />
      </div>
      <Dialog
        description="Review the exact project, target and consequences before confirming."
        footer={
          <>
            <button className="inventory-toolbar-button" onClick={() => setIntent(null)} type="button">
              Cancel
            </button>
            <button
              className="inventory-button-primary"
              disabled={!canWrite || !intentCurrent}
              onClick={() => {
                if (!intent || !intentCurrent) return;
                if (intent.kind === "destination")
                  void mutate({
                    path: `${base}/destinations/${encodeURIComponent(intent.destination.id)}`,
                    method: "PATCH",
                    destinationId: intent.destination.id,
                    body: {
                      expected_revision: intent.destination.revision,
                      ...intent.patch,
                    },
                    expectsSecret: intent.patch.rotate_secret === true,
                    success:
                      "Destination updated. Old queued/retry work was cancelled; in-flight sends cannot be recalled.",
                  });
                else
                  void mutate({
                    path: `${base}/deliveries/${encodeURIComponent(intent.delivery.id)}/redrive`,
                    method: "POST",
                    deliveryId: intent.delivery.id,
                    body: { expected_revision: intent.delivery.revision },
                    success:
                      "Redrive accepted for the original event and destination. This is not a delivery confirmation.",
                  });
              }}
              type="button"
            >
              {intent?.kind === "redrive" ? "Confirm redrive" : "Confirm destination change"}
            </button>
          </>
        }
        onClose={() => setIntent(null)}
        open={!!intent}
        title={intent?.kind === "redrive" ? "Review notification redrive" : "Review destination change"}
      >
        <div className="space-y-3 [overflow-wrap:anywhere] text-sm">
          <p>
            Project: <strong>{selectedProjectName || "Project"}</strong> <code>{projectId}</code>
          </p>
          {intent?.kind === "destination" ? (
            <>
              <p>
                Destination: <strong>{intent.destination.label}</strong> ·{" "}
                {intent.destination.target_hint} · revision {intent.destination.revision}
              </p>
              <p>
                {intent.patch.rotate_secret
                  ? "Rotate the webhook signing secret. The new value is shown once; update the recipient securely."
                  : intent.patch.enabled === false
                    ? "Disable future attempts for this destination."
                    : intent.patch.enabled === true
                      ? "Enable this destination for future events."
                      : "Save the reviewed destination label or target changes."}
              </p>
              {intent.patch.label ? (
                <p>
                  New label: <strong>{intent.patch.label}</strong>
                </p>
              ) : null}
              {intent.patch.target ? (
                <p className="break-all">New target: {intent.patch.target}</p>
              ) : null}
              <p>
                Every configuration change cancels pending/retry deliveries for the previous revision. A
                send already in flight may have reached the recipient.
              </p>
            </>
          ) : intent ? (
            <>
              <p>
                Delivery: <code className="break-all">{intent.delivery.id}</code> ·{" "}
                {intent.delivery.destination_label} · revision {intent.delivery.revision}
              </p>
              <p>
                Retry the original event and original destination. This consumes one of two manual
                redrives and can duplicate an external notification after an unconfirmed earlier attempt.
                Expired or changed destinations/events are rejected.
              </p>
            </>
          ) : null}
          {!intentCurrent ? (
            <p className="text-amber-800 dark:text-amber-200">
              The selected target changed. Reload current configuration and history.
            </p>
          ) : null}
        </div>
      </Dialog>
    </section>
  );
}
