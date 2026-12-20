import {
  createContext,
  type ReactNode,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { Link } from "react-router-dom";

import { Dialog } from "@/components/dialog";
import { StatusBanner } from "@/components/status-banner";
import { authenticatedSessionIdentity, useSessionGeneration } from "@/lib/auth";

export type NotificationOperation = {
  id: symbol;
  subjectId: string;
  generation: number;
  projectId: string;
};
type SecretDisclosure = {
  operation: NotificationOperation;
  projectName: string;
  destinationId: string;
  destinationLabel: string;
  secret: string;
};
type Recovery = {
  operation: NotificationOperation;
  message: string;
  revision: number;
};
type DisclosureContext = {
  busy: boolean;
  recovery: { projectId: string; revision: number } | null;
  begin: (projectId: string, generation: number) => NotificationOperation | null;
  finish: (operation: NotificationOperation) => void;
  disclose: (operation: NotificationOperation, value: Omit<SecretDisclosure, "operation">) => boolean;
  recover: (operation: NotificationOperation, message: string) => void;
  invalidateProject: (operation: NotificationOperation) => void;
  withdraw: (projectId: string, generation: number) => void;
};
const Context = createContext<DisclosureContext | null>(null);
function current(operation: NotificationOperation): boolean {
  const identity = authenticatedSessionIdentity();
  return identity?.subjectId === operation.subjectId && identity.generation === operation.generation;
}

/** Ephemeral, actor-bound UI handoff; no persistence or query-cache participation.
 * It survives route changes so a pending mutation's one-time response is not lost.
 */
export function NotificationDisclosureProvider({ children }: { children: ReactNode }) {
  const generation = useSessionGeneration();
  const operationRef = useRef<NotificationOperation | null>(null);
  const withdrawnOperations = useRef(new WeakSet<NotificationOperation>());
  const [operation, setOperation] = useState<NotificationOperation | null>(null);
  const [secret, setSecret] = useState<SecretDisclosure | null>(null);
  const secretRef = useRef<SecretDisclosure | null>(null);
  const secretInput = useRef<HTMLInputElement | null>(null);
  const [acknowledged, setAcknowledged] = useState(false);
  const [discard, setDiscard] = useState(false);
  const [copyNotice, setCopyNotice] = useState<string | null>(null);
  const [recovery, setRecovery] = useState<Recovery | null>(null);
  const [recoveryOpen, setRecoveryOpen] = useState(false);
  const [contextChanged, setContextChanged] = useState(false);
  const visibleSecret = secret && current(secret.operation) ? secret : null;
  const visibleRecovery = recovery && current(recovery.operation) ? recovery : null;
  const activeOperation = operation && current(operation) ? operation : null;

  useEffect(() => {
    if (secret && !current(secret.operation)) {
      setSecret(null);
      secretRef.current = null;
      setContextChanged(true);
    }
    if (operationRef.current && !current(operationRef.current)) {
      operationRef.current = null;
      setOperation(null);
    }
    // Recovery metadata never follows a different browser identity/profile.
    setRecovery(null);
    setRecoveryOpen(false);
  }, [generation]);

  useLayoutEffect(() => {
    const pending = activeOperation || (!acknowledged ? visibleSecret?.operation : null);
    if (!pending) return;
    const warn = (event: BeforeUnloadEvent) => {
      if (!current(pending)) return;
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [visibleSecret, acknowledged, activeOperation]);

  function closeSecret() {
    if (!acknowledged) {
      setDiscard(true);
      return;
    }
    setSecret(null);
    secretRef.current = null;
  }
  const value: DisclosureContext = {
    busy: !!activeOperation || !!visibleSecret,
    recovery: visibleRecovery
      ? {
          projectId: visibleRecovery.operation.projectId,
          revision: visibleRecovery.revision,
        }
      : null,
    begin(projectId, expectedGeneration) {
      const identity = authenticatedSessionIdentity();
      if (
        !identity ||
        identity.generation !== expectedGeneration ||
        operationRef.current ||
        secretRef.current
      )
        return null;
      const next = { ...identity, projectId, id: Symbol() };
      operationRef.current = next;
      setOperation(next);
      setRecoveryOpen(false);
      return next;
    },
    finish(completed) {
      if (operationRef.current !== completed) return;
      operationRef.current = null;
      setOperation(null);
    },
    disclose(completed, details) {
      if (
        operationRef.current !== completed ||
        !current(completed) ||
        withdrawnOperations.current.has(completed)
      )
        return false;
      setAcknowledged(false);
      setDiscard(false);
      setCopyNotice(null);
      const next = { ...details, operation: completed };
      secretRef.current = next;
      setSecret(next);
      return true;
    },
    recover(completed, message) {
      if (
        operationRef.current === completed &&
        current(completed) &&
        !withdrawnOperations.current.has(completed)
      ) {
        setRecovery((previous) => ({
          operation: completed,
          message,
          revision: (previous?.revision || 0) + 1,
        }));
        setRecoveryOpen(true);
      }
    },
    invalidateProject(completed) {
      if (
        operationRef.current === completed &&
        current(completed) &&
        !withdrawnOperations.current.has(completed)
      ) {
        setRecovery((previous) => ({
          operation: completed,
          message: "Notification configuration changed.",
          revision: (previous?.revision || 0) + 1,
        }));
      }
    },
    withdraw(projectId, expectedGeneration) {
      const identity = authenticatedSessionIdentity();
      if (!identity || identity.generation !== expectedGeneration) return;
      const matches = (candidate: NotificationOperation) =>
        current(candidate) && candidate.projectId === projectId;
      if (operationRef.current && matches(operationRef.current))
        withdrawnOperations.current.add(operationRef.current);
      if (secretRef.current && matches(secretRef.current.operation)) {
        secretRef.current = null;
        setSecret(null);
        setContextChanged(true);
      }
      if (recovery && matches(recovery.operation)) {
        setRecovery(null);
        setRecoveryOpen(false);
      }
    },
  };
  return (
    <Context.Provider value={value}>
      {children}
      <Dialog
        description="This signing secret is displayed once. Store it in the recipient's secret store before closing."
        onClose={closeSecret}
        open={!!visibleSecret}
        title="Save webhook signing secret"
        footer={
          <>
            <button className="inventory-toolbar-button" onClick={() => setDiscard(true)} type="button">
              Close without saving…
            </button>
            <button
              className="inventory-button-primary"
              disabled={!acknowledged}
              onClick={closeSecret}
              type="button"
            >
              Done
            </button>
          </>
        }
      >
        {visibleSecret ? (
          <div className="space-y-4">
            <dl className="grid min-w-0 gap-2 [overflow-wrap:anywhere] text-sm">
              <div>
                <dt className="font-semibold">Project</dt>
                <dd>
                  {visibleSecret.projectName} <code>{visibleSecret.operation.projectId}</code>
                </dd>
              </div>
              <div>
                <dt className="font-semibold">Destination</dt>
                <dd>
                  {visibleSecret.destinationLabel} <code>{visibleSecret.destinationId}</code>
                </dd>
              </div>
            </dl>
            <label className="block text-sm font-semibold">
              Webhook signing secret
              <input
                autoComplete="off"
                className="mt-1 w-full rounded-md border p-2 font-mono text-sm dark:bg-slate-900"
                onFocus={(event) => event.target.select()}
                readOnly
                ref={secretInput}
                spellCheck={false}
                value={visibleSecret.secret}
              />
            </label>
            <button
              className="inventory-toolbar-button"
              onClick={async () => {
                const captured = visibleSecret;
                try {
                  if (!current(captured.operation) || secretRef.current !== captured) return;
                  if (navigator.clipboard?.writeText)
                    await navigator.clipboard.writeText(captured.secret);
                  else {
                    // Keep legacy copy selection inside the modal's focus boundary.
                    secretInput.current?.focus();
                    secretInput.current?.select();
                    if (!document.execCommand("copy")) throw new Error("Copy unavailable");
                  }
                  if (current(captured.operation) && secretRef.current === captured)
                    setCopyNotice("Secret copied. Save it securely before acknowledging.");
                } catch {
                  if (current(captured.operation) && secretRef.current === captured)
                    setCopyNotice("Copy failed. Select the secret and copy it manually before closing.");
                }
              }}
              type="button"
            >
              Copy signing secret
            </button>
            {copyNotice ? (
              <p className="text-sm text-muted" role="status">
                {copyNotice}
              </p>
            ) : null}
            <label className="flex items-start gap-2 text-sm">
              <input
                checked={acknowledged}
                onChange={(event) => setAcknowledged(event.target.checked)}
                type="checkbox"
              />
              I saved this signing secret securely
            </label>
            {discard ? (
              <StatusBanner title="The secret cannot be shown again" tone="warning">
                <p>
                  If it has not been saved, you must explicitly rotate the webhook signing secret after
                  reloading the destination.
                </p>
                <button
                  className="inventory-toolbar-button mt-3"
                  onClick={() => {
                    secretRef.current = null;
                    setSecret(null);
                  }}
                  type="button"
                >
                  Discard secret and close
                </button>
              </StatusBanner>
            ) : null}
          </div>
        ) : null}
      </Dialog>
      <Dialog
        onClose={() => setRecoveryOpen(false)}
        open={!!visibleRecovery && recoveryOpen}
        title="Notification change needs review"
      >
        <p className="text-sm">{visibleRecovery?.message}</p>
        {visibleRecovery ? (
          <Link
            className="inventory-button-primary mt-4"
            onClick={() => setRecoveryOpen(false)}
            to={`/projects/${encodeURIComponent(visibleRecovery.operation.projectId)}/notifications`}
          >
            Open project notifications
          </Link>
        ) : null}
      </Dialog>
      <Dialog
        onClose={() => setContextChanged(false)}
        open={contextChanged && !visibleSecret}
        title="Unfinished signing secret cleared"
      >
        <p className="text-sm">
          Your session, security profile or project access changed. An unfinished signing secret was
          cleared. With an authorized account, reload destinations and rotate the signing secret if it
          was not saved.
        </p>
      </Dialog>
    </Context.Provider>
  );
}

export function useNotificationDisclosure(): DisclosureContext {
  const context = useContext(Context);
  if (!context) throw new Error("NotificationDisclosureProvider is required.");
  return context;
}
