import { authenticatedSessionIdentity, onAuthenticationBoundary } from "@/lib/auth";
import { API_BASE } from "@/lib/runtime-config";

// Only descriptive, unaudited reference data belongs here. Every mounted view
// still makes a fresh server request; snapshots are explicitly stale presentation.
export type ReferenceScope = {
  subjectId: string;
  generation: number;
  projectId: string;
  kind: "finding-policy-catalog";
  parameters: string;
  snapshot: string;
  schema: number;
};
type Snapshot = { text: string; confirmedAt: number; bytes: number };
type Flight = { controller: AbortController; subscribers: Set<symbol>; promise: Promise<unknown>; settled: boolean; scope: ReferenceScope };
const MAX_AGE_MS = 15_000;
const MAX_ENTRIES = 32;
const MAX_ENTRY_BYTES = 256 * 1024;
const MAX_BYTES = 8 * 1024 * 1024;

function cancelled(): DOMException {
  return new DOMException("The reference read no longer belongs to the active browser scope.", "AbortError");
}

export function referenceKey(scope: ReferenceScope): string {
  const parameters = new URLSearchParams(scope.parameters);
  parameters.sort();
  return JSON.stringify([API_BASE, scope.subjectId, scope.generation, scope.projectId, scope.kind, parameters.toString(), scope.snapshot, scope.schema]);
}

export class ReferenceQueryStore {
  private readonly snapshots = new Map<string, Snapshot>();
  private readonly flights = new Map<string, Flight>();
  private bytes = 0;
  private revision = 0;
  private projectId = "";

  private current(scope: ReferenceScope): boolean {
    const identity = authenticatedSessionIdentity();
    return identity?.subjectId === scope.subjectId && identity.generation === scope.generation
      && (!this.projectId || this.projectId === scope.projectId);
  }

  activateProject(projectId: string): void {
    if (this.projectId === projectId) return;
    this.projectId = projectId;
    this.clear();
  }

  clear(): void {
    this.revision += 1;
    this.snapshots.clear();
    this.bytes = 0;
    for (const flight of this.flights.values()) flight.controller.abort();
    this.flights.clear();
  }

  invalidateSnapshots(): void {
    this.revision += 1;
    this.snapshots.clear();
    this.bytes = 0;
  }

  snapshot<T>(scope: ReferenceScope): { value: T; confirmedAt: number } | null {
    if (!this.current(scope)) return null;
    const key = referenceKey(scope);
    const entry = this.snapshots.get(key);
    if (!entry) return null;
    if (Date.now() - entry.confirmedAt > MAX_AGE_MS) {
      this.snapshots.delete(key);
      this.bytes -= entry.bytes;
      return null;
    }
    this.snapshots.delete(key);
    this.snapshots.set(key, entry);
    return { value: JSON.parse(entry.text) as T, confirmedAt: entry.confirmedAt };
  }

  private remember(scope: ReferenceScope, value: unknown): void {
    if (!this.current(scope)) return;
    const text = JSON.stringify(value);
    if (typeof text !== "string") return;
    const bytes = new TextEncoder().encode(text).byteLength;
    if (bytes > MAX_ENTRY_BYTES) return;
    const key = referenceKey(scope);
    const previous = this.snapshots.get(key);
    if (previous) { this.bytes -= previous.bytes; this.snapshots.delete(key); }
    this.snapshots.set(key, { text, bytes, confirmedAt: Date.now() });
    this.bytes += bytes;
    while (this.snapshots.size > MAX_ENTRIES || this.bytes > MAX_BYTES) {
      const oldest = this.snapshots.keys().next().value as string;
      this.bytes -= this.snapshots.get(oldest)!.bytes;
      this.snapshots.delete(oldest);
    }
  }

  /** Coalesce only concurrent reads of this allowlisted reference, never a new intent from a snapshot. */
  request<T>(scope: ReferenceScope, loader: (signal: AbortSignal) => Promise<T>, signal?: AbortSignal): Promise<T> {
    if (!this.current(scope) || signal?.aborted) return Promise.reject(cancelled());
    const key = referenceKey(scope);
    let flight = this.flights.get(key);
    if (!flight) {
      const controller = new AbortController();
      const revision = this.revision;
      const created: Flight = { controller, scope, subscribers: new Set(), settled: false, promise: Promise.resolve() };
      created.promise = Promise.resolve().then(() => {
        if (controller.signal.aborted || !this.current(scope)) throw cancelled();
        return loader(controller.signal);
      }).then((value) => {
        if (controller.signal.aborted || !this.current(scope)) throw cancelled();
        if (revision === this.revision) this.remember(scope, value);
        return value;
      }).catch((error: unknown) => {
        if (error && typeof error === "object" && "status" in error && (error.status === 401 || error.status === 403)) this.invalidateSnapshots();
        throw error;
      }).finally(() => {
        created.settled = true;
        if (this.flights.get(key) === created) this.flights.delete(key);
      });
      flight = created;
      this.flights.set(key, created);
    }
    const shared = flight;
    return new Promise<T>((resolve, reject) => {
      const subscriber = Symbol();
      let done = false;
      shared.subscribers.add(subscriber);
      const release = () => {
        signal?.removeEventListener("abort", abort);
        shared.controller.signal.removeEventListener("abort", abort);
        shared.subscribers.delete(subscriber);
        if (!shared.settled && shared.subscribers.size === 0) {
          shared.controller.abort();
          if (this.flights.get(key) === shared) this.flights.delete(key);
        }
      };
      const abort = () => {
        if (done) return;
        done = true;
        release();
        reject(cancelled());
      };
      signal?.addEventListener("abort", abort, { once: true });
      shared.controller.signal.addEventListener("abort", abort, { once: true });
      shared.promise.then((value) => {
        if (done) return;
        done = true;
        release();
        if (!this.current(scope) || shared.controller.signal.aborted) reject(cancelled());
        else resolve(structuredClone(value) as T);
      }, (error: unknown) => {
        if (done) return;
        done = true;
        release();
        reject(error);
      });
    });
  }
}

export const referenceQueries = new ReferenceQueryStore();
const unsubscribe = onAuthenticationBoundary(() => referenceQueries.clear());
if (import.meta.hot) import.meta.hot.dispose(unsubscribe);
