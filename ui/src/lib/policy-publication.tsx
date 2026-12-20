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
import { StatusBanner } from "@/components/status-banner";
import { authenticatedSessionIdentity, useSessionGeneration } from "@/lib/auth";

export type PolicyPublicationOperation = {
  id: symbol;
  subjectId: string;
  generation: number;
  projectId: string;
  sequence: number;
};
export type PolicyPublicationOutcome = {
  projectId: string;
  sequence: number;
  status: "confirmed" | "uncertain" | "denied" | "rejected";
};
type ContextValue = {
  busy: boolean;
  outcome: PolicyPublicationOutcome | null;
  begin: (projectId: string, generation: number) => PolicyPublicationOperation | null;
  complete: (
    operation: PolicyPublicationOperation,
    status: PolicyPublicationOutcome["status"],
    announce: boolean,
  ) => void;
};
const Context = createContext<ContextValue | null>(null);
function current(operation: PolicyPublicationOperation) {
  const identity = authenticatedSessionIdentity();
  return identity?.subjectId === operation.subjectId && identity.generation === operation.generation;
}
/** One bounded operation/outcome handoff. No policy settings, notes or evidence are retained here. */
export function PolicyPublicationProvider({ children }: { children: ReactNode }) {
  const generation = useSessionGeneration();
  const pendingRef = useRef<PolicyPublicationOperation | null>(null);
  const nextSequence = useRef(0);
  const [pending, setPending] = useState<PolicyPublicationOperation | null>(null);
  const [outcome, setOutcome] = useState<{
    operation: PolicyPublicationOperation;
    status: PolicyPublicationOutcome["status"];
  } | null>(null);
  const [notice, setNotice] = useState(false);
  const active = pending && current(pending) ? pending : null;
  const visibleOutcome = outcome && current(outcome.operation) ? outcome : null;
  useEffect(() => {
    if (pendingRef.current && !current(pendingRef.current)) {
      pendingRef.current = null;
      setPending(null);
    }
    setOutcome(null);
    setNotice(false);
  }, [generation]);
  useLayoutEffect(() => {
    if (!active) return;
    const warn = (event: BeforeUnloadEvent) => {
      if (!current(active)) return;
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [active]);
  const value: ContextValue = {
    busy: !!active,
    outcome: visibleOutcome
      ? {
          projectId: visibleOutcome.operation.projectId,
          sequence: visibleOutcome.operation.sequence,
          status: visibleOutcome.status,
        }
      : null,
    begin(projectId, expectedGeneration) {
      const identity = authenticatedSessionIdentity();
      if (!identity || identity.generation !== expectedGeneration || pendingRef.current) return null;
      const operation = { ...identity, projectId, sequence: ++nextSequence.current, id: Symbol() };
      pendingRef.current = operation;
      setPending(operation);
      setNotice(false);
      return operation;
    },
    complete(operation, status, announce) {
      if (pendingRef.current !== operation || !current(operation)) return;
      pendingRef.current = null;
      setPending(null);
      setOutcome({ operation, status });
      setNotice(announce);
    },
  };
  return (
    <Context.Provider value={value}>
      {children}
      {notice && visibleOutcome ? (
        <aside
          aria-label="Policy publication outcome"
          className="fixed bottom-24 left-3 right-3 z-40 mx-auto max-w-xl rounded-lg shadow-xl"
        >
          <StatusBanner
            title="Policy publication needs review"
            tone={visibleOutcome.status === "confirmed" ? "info" : "warning"}
          >
            <p className="text-sm">
              {visibleOutcome?.status === "confirmed"
                ? "A policy publication was confirmed after navigation."
                : visibleOutcome?.status === "denied" || visibleOutcome?.status === "rejected"
                  ? "A policy publication was rejected after navigation."
                  : "A policy publication outcome could not be confirmed after navigation. The server may have applied the change."}{" "}
              Review the current configuration and immutable history before making another publication.
              The operation was not replayed.
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              <Link
                className="inventory-button-primary"
                onClick={() => setNotice(false)}
                to={`/projects/${encodeURIComponent(visibleOutcome.operation.projectId)}/policies`}
              >
                Open project policy settings
              </Link>
              <button
                className="inventory-toolbar-button"
                onClick={() => setNotice(false)}
                type="button"
              >
                Dismiss publication notice
              </button>
            </div>
          </StatusBanner>
        </aside>
      ) : null}
    </Context.Provider>
  );
}
export function usePolicyPublication(): ContextValue {
  const value = useContext(Context);
  if (!value) throw new Error("PolicyPublicationProvider is required.");
  return value;
}
