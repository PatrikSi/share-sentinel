import { Dispatch, SetStateAction, useCallback, useLayoutEffect, useRef, useState } from "react";

export type LatestQueryStatus = "idle" | "loading" | "refreshing" | "ready" | "stale" | "unavailable";

export type LatestQueryState = {
  status: LatestQueryStatus;
  error: string | null;
  lastConfirmedAt: string | null;
};

export type LatestQueryResult<T> =
  | { status: "success"; data: T }
  | { status: "error"; error: Error }
  | { status: "superseded" };

const INITIAL_STATE: LatestQueryState = {
  status: "idle",
  error: null,
  lastConfirmedAt: null,
};

function normalizeError(error: unknown, fallback: string): Error {
  if (error instanceof Error && error.message.trim()) return error;
  if (error && typeof error === "object" && "message" in error && typeof error.message === "string" && error.message.trim()) {
    return new Error(error.message);
  }
  return new Error(fallback);
}

/**
 * Runs at most one query for a mounted consumer. Starting or resetting a query
 * aborts the previous request, and response identity is checked even when a
 * transport ignores AbortSignal. Confirmed data is retained across refreshes.
 */
export function useLatestQuery<T>(initialData: T): {
  data: T;
  setData: Dispatch<SetStateAction<T>>;
  state: LatestQueryState;
  run: (loader: (signal: AbortSignal) => Promise<T>, fallbackError?: string, callerSignal?: AbortSignal) => Promise<LatestQueryResult<T>>;
  cancel: () => void;
  reset: (nextData: T) => void;
} {
  const [data, setData] = useState<T>(initialData);
  const [state, setState] = useState<LatestQueryState>(INITIAL_STATE);
  const sequenceRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);

  const run = useCallback(
    async (loader: (signal: AbortSignal) => Promise<T>, fallbackError = "The latest data could not be loaded.", callerSignal?: AbortSignal): Promise<LatestQueryResult<T>> => {
      if (!mountedRef.current || callerSignal?.aborted) return { status: "superseded" };
      controllerRef.current?.abort();
      const controller = new AbortController();
      controllerRef.current = controller;
      const sequence = ++sequenceRef.current;
      const abortFromCaller = () => {
        controller.abort(callerSignal?.reason);
        if (!mountedRef.current || sequenceRef.current !== sequence) return;
        controllerRef.current = null;
        setState((current) => ({ ...current, status: current.lastConfirmedAt ? "ready" : "idle", error: null }));
      };
      callerSignal?.addEventListener("abort", abortFromCaller, { once: true });

      setState((current) => ({
        ...current,
        status: current.lastConfirmedAt ? "refreshing" : "loading",
        error: null,
      }));

      try {
        const result = await loader(controller.signal);
        if (!mountedRef.current || controller.signal.aborted || sequenceRef.current !== sequence) return { status: "superseded" };
        setData(result);
        setState({
          status: "ready",
          error: null,
          lastConfirmedAt: new Date().toISOString(),
        });
        return { status: "success", data: result };
      } catch (error) {
        if (!mountedRef.current || controller.signal.aborted || sequenceRef.current !== sequence) {
          return { status: "superseded" };
        }
        const normalized = normalizeError(error, fallbackError);
        setState((current) => ({
          ...current,
          status: current.lastConfirmedAt ? "stale" : "unavailable",
          error: normalized.message,
        }));
        return { status: "error", error: normalized };
      } finally {
        callerSignal?.removeEventListener("abort", abortFromCaller);
        if (sequenceRef.current === sequence) controllerRef.current = null;
      }
    },
    [],
  );

  const cancel = useCallback(() => {
    if (!controllerRef.current) return;
    controllerRef.current.abort();
    controllerRef.current = null;
    sequenceRef.current += 1;
    if (!mountedRef.current) return;
    setState((current) => ({
      ...current,
      status: current.lastConfirmedAt ? "ready" : "idle",
      error: null,
    }));
  }, []);

  const reset = useCallback((nextData: T) => {
    controllerRef.current?.abort();
    controllerRef.current = null;
    sequenceRef.current += 1;
    if (!mountedRef.current) return;
    setData(nextData);
    setState(INITIAL_STATE);
  }, []);

  // Layout cleanup runs before consumers' passive-effect cleanup functions.
  // This lets `cancel` remain a user-visible transition while disposal never
  // schedules state updates for an unmounting component.
  useLayoutEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      controllerRef.current?.abort();
      controllerRef.current = null;
      sequenceRef.current += 1;
    };
  }, []);

  return { data, setData, state, run, cancel, reset };
}
