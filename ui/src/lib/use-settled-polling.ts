import { useEffect, useRef } from "react";

import { useSession, useSessionGeneration } from "@/lib/auth";

type PollOptions = {
  enabled: boolean;
  scope: string;
  intervalMs: number;
  errorIntervalMs?: number;
  run: (signal: AbortSignal) => Promise<unknown> | void;
};

/** One settled request per consumer; hidden/offline pages never start new ticks. */
export function useSettledPolling({ enabled, scope, intervalMs, errorIntervalMs = intervalMs * 2, run }: PollOptions): void {
  const latestRun = useRef(run);
  latestRun.current = run;
  const generation = useSessionGeneration();
  const session = useSession();
  const authenticated = session.status === "authenticated" && !!session.user;
  useEffect(() => {
    if (!enabled || !authenticated) return;
    let disposed = false;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let request: AbortController | null = null;
    let failures = 0;
    let refreshOnSettlement = false;
    const active = () => document.visibilityState !== "hidden" && navigator.onLine !== false;
    let wasActive = active();
    const clearTimer = () => {
      if (timer !== null) clearTimeout(timer);
      timer = null;
    };
    const schedule = (delay: number) => {
      clearTimer();
      if (!disposed && active()) timer = setTimeout(() => { void tick(); }, delay);
    };
    const tick = async () => {
      timer = null;
      if (disposed || request || !active()) return;
      const controller = new AbortController();
      request = controller;
      try {
        await latestRun.current(controller.signal);
        failures = 0;
      } catch {
        failures = Math.min(failures + 1, 5);
      } finally {
        if (request === controller) request = null;
        if (disposed || controller.signal.aborted) return;
        const delay = failures ? Math.min(60_000, errorIntervalMs * 2 ** (failures - 1)) : intervalMs;
        const jittered = Math.round(delay * (0.9 + Math.random() * 0.2));
        schedule(refreshOnSettlement ? 0 : jittered);
        refreshOnSettlement = false;
      }
    };
    const activityChanged = () => {
      const nowActive = active();
      if (!nowActive) clearTimer();
      else if (!wasActive) {
        if (request) refreshOnSettlement = true;
        else schedule(0);
      }
      wasActive = nowActive;
    };
    document.addEventListener("visibilitychange", activityChanged);
    window.addEventListener("online", activityChanged);
    window.addEventListener("offline", activityChanged);
    schedule(Math.round(intervalMs * (0.9 + Math.random() * 0.2)));
    return () => {
      disposed = true;
      clearTimer();
      request?.abort();
      document.removeEventListener("visibilitychange", activityChanged);
      window.removeEventListener("online", activityChanged);
      window.removeEventListener("offline", activityChanged);
    };
  }, [enabled, authenticated, scope, generation, intervalMs, errorIntervalMs]);
}
