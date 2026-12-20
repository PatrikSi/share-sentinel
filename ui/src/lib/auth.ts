import { useSyncExternalStore } from "react";

import { boundedFetch, responseErrorMessage } from "@/lib/bounded-fetch";
import { API_BASE, CSRF_COOKIE_NAME, CSRF_HEADER_NAME } from "@/lib/runtime-config";

export type SessionUser = {
  id: string;
  email: string;
  is_active: boolean;
  is_sysadmin: boolean;
  is_approved: boolean;
  approved_at: string | null;
  approved_by_user_id: string | null;
  ui_theme: string;
};

export type SessionSnapshot = {
  status: "unknown" | "authenticated" | "anonymous" | "error";
  user: SessionUser | null;
  error: string | null;
  securityChange?: "password_changed" | "sessions_revoked" | null;
};

type Listener = () => void;

const listeners = new Set<Listener>();
let snapshot: SessionSnapshot = { status: "unknown", user: null, error: null };
let bootstrapPromise: Promise<SessionSnapshot> | null = null;
let bootstrapGeneration: number | null = null;
let refreshPromise: Promise<boolean> | null = null;
let refreshGeneration: number | null = null;
let authGeneration = 0;

function emit(next: SessionSnapshot, invalidate = false): void {
  const previousUser = snapshot.user;
  const nextUser = next.user;
  const securityProfileChanged = previousUser && nextUser && (
    previousUser.is_sysadmin !== nextUser.is_sysadmin || previousUser.is_active !== nextUser.is_active
    || previousUser.is_approved !== nextUser.is_approved
  );
  if (invalidate || securityProfileChanged || previousUser?.id !== nextUser?.id || snapshot.status !== next.status) authGeneration += 1;
  snapshot = next;
  listeners.forEach((listener) => listener());
}

function subscribe(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function getSnapshot(): SessionSnapshot {
  return snapshot;
}

function getCookieValue(name: string): string | null {
  if (typeof document === "undefined") return null;
  const prefix = `${name}=`;
  for (const part of document.cookie.split(";")) {
    const trimmed = part.trim();
    if (trimmed.startsWith(prefix)) {
      return decodeURIComponent(trimmed.slice(prefix.length));
    }
  }
  return null;
}

async function fetchCurrentUser(): Promise<SessionUser | null> {
  const response = await boundedFetch(`${API_BASE}/auth/me`, { credentials: "include" });
  if (response.status === 401 || response.status === 403) return null;
  if (!response.ok) throw new Error(await responseErrorMessage(response));
  return (await response.json()) as SessionUser;
}

async function refreshSessionOnce(): Promise<boolean> {
  const headers = new Headers();
  const csrfToken = getCookieValue(CSRF_COOKIE_NAME);
  if (csrfToken) {
    headers.set(CSRF_HEADER_NAME, csrfToken);
  }

  const response = await boundedFetch(`${API_BASE}/auth/refresh`, {
    method: "POST",
    credentials: "include",
    headers,
  });
  if (response.status === 401 || response.status === 403) return false;
  if (!response.ok) throw new Error(await responseErrorMessage(response));
  return true;
}

export async function refreshSession(): Promise<boolean> {
  const generation = authGeneration;
  if (!refreshPromise || refreshGeneration !== generation) {
    const promise = refreshSessionOnce().then((refreshed) => generation === authGeneration && refreshed).finally(() => {
      if (refreshPromise === promise) {
        refreshPromise = null;
        refreshGeneration = null;
      }
    });
    refreshPromise = promise;
    refreshGeneration = generation;
  }
  return refreshPromise;
}

export async function bootstrapSession(): Promise<SessionSnapshot> {
  if (snapshot.status !== "unknown") return snapshot;
  const generation = authGeneration;
  if (bootstrapPromise && bootstrapGeneration === generation) return bootstrapPromise;

  const promise = (async () => {
    try {
      let user = await fetchCurrentUser();
      if (generation !== authGeneration) return snapshot;
      if (!user && getCookieValue(CSRF_COOKIE_NAME)) {
        const refreshed = await refreshSession();
        if (generation !== authGeneration) return snapshot;
        if (refreshed) {
          user = await fetchCurrentUser();
          if (generation !== authGeneration) return snapshot;
        }
      }
      if (user) {
        markSessionAuthenticated(user);
      } else {
        markSessionAnonymous();
      }
    } catch (error) {
      if (generation === authGeneration) markSessionError(error instanceof Error ? error.message : "The session service is unavailable.");
    }
    return snapshot;
  })().finally(() => {
    if (bootstrapPromise === promise) {
      bootstrapPromise = null;
      bootstrapGeneration = null;
    }
  });

  bootstrapPromise = promise;
  bootstrapGeneration = generation;
  return promise;
}

export function useSession(): SessionSnapshot {
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

export function sessionIsAnonymous(): boolean {
  return snapshot.status === "anonymous";
}

/** Changes at login/logout and known security-profile changes, not theme/email updates. */
export function useSessionGeneration(): number {
  return useSyncExternalStore(subscribe, sessionGeneration, sessionGeneration);
}

export function sessionGeneration(): number {
  return authGeneration;
}

export function authenticatedSessionIdentity(): { subjectId: string; generation: number } | null {
  return snapshot.status === "authenticated" && snapshot.user
    ? { subjectId: snapshot.user.id, generation: authGeneration }
    : null;
}

export function onAuthenticationBoundary(listener: () => void): () => void {
  let generation = authGeneration;
  return subscribe(() => {
    if (generation === authGeneration) return;
    generation = authGeneration;
    listener();
  });
}

export function markSessionAuthenticated(user: SessionUser): void {
  emit({ status: "authenticated", user, error: null });
}

export function markSessionAnonymous(securityChange: SessionSnapshot["securityChange"] = null): void {
  emit({
    status: "anonymous", user: null, error: null,
    // Keep a confirmed account-security outcome through anonymous redirects or
    // late unauthorized responses. A new authenticated session clears it.
    securityChange: securityChange || (snapshot.status === "anonymous" ? snapshot.securityChange : null),
  });
}

export function markSessionError(message: string): void {
  emit({ status: "error", user: null, error: message });
}

export async function logoutSession(): Promise<void> {
  const generation = authGeneration;
  const headers = new Headers();
  const csrfToken = getCookieValue(CSRF_COOKIE_NAME);
  if (csrfToken) {
    headers.set(CSRF_HEADER_NAME, csrfToken);
  }
  const response = await boundedFetch(`${API_BASE}/auth/logout`, {
    method: "POST",
    credentials: "include",
    headers,
  });
  if (generation !== authGeneration) throw new Error("The browser session changed while sign-out was pending. Check the current sign-in state before trying again.");
  if (response.ok || response.status === 401) return;
  throw new Error(await responseErrorMessage(response));
}

export function resetSession(): void {
  emit({ status: "unknown", user: null, error: null }, true);
}
