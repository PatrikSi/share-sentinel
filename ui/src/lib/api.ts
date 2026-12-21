import { markSessionAnonymous, refreshSession, sessionGeneration, sessionIsAnonymous } from "@/lib/auth";
import {
  BLOB_REQUEST_TIMEOUT_MS,
  boundedFetch,
  DEFAULT_REQUEST_TIMEOUT_MS,
  errorMessageFromBody,
  responseErrorMessage,
} from "@/lib/bounded-fetch";
import { API_BASE, CSRF_COOKIE_NAME, CSRF_HEADER_NAME } from "@/lib/runtime-config";
import { referenceQueries } from "@/lib/reference-query";

export { responseErrorMessage } from "@/lib/bounded-fetch";

const UNSAFE_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);
const UPLOAD_TIMEOUT_MS = 4 * 60 * 60 * 1000;

export class ApiError extends Error {
  constructor(message: string, public readonly status: number, public readonly detailCode: string | null = null) {
    super(message);
    this.name = "ApiError";
  }
}

function detailCodeFromBody(body: string): string | null {
  try {
    const parsed: unknown = JSON.parse(body);
    if (!parsed || typeof parsed !== "object" || !("detail" in parsed)) return null;
    const detail = parsed.detail;
    if (!detail || typeof detail !== "object" || !("code" in detail)) return null;
    return typeof detail.code === "string" && /^[A-Z][A-Z0-9_]{0,95}$/.test(detail.code) ? detail.code : null;
  } catch {
    return null;
  }
}

function sessionChangedError(): Error {
  return new Error("The browser session changed before this request could be confirmed. Automatic retries were stopped. Review current state before trying again.");
}

function requireCurrentSession(generation: number): void {
  if (generation !== sessionGeneration()) throw sessionChangedError();
}

function loginRedirectPath(): string {
  const next = `${window.location.pathname}${window.location.search}${window.location.hash}`;
  if (!next || next === "/") {
    return "/";
  }
  return `/?next=${encodeURIComponent(next)}`;
}

function handleUnauthorized(): void {
  const alreadyAnonymous = sessionIsAnonymous();
  markSessionAnonymous();
  // A late response from the previous authenticated screen must not reload the
  // login page and discard its confirmed account-security outcome.
  if (!alreadyAnonymous && window.location.pathname !== "/") window.location.href = loginRedirectPath();
}

function parseResponseText(contentType: string, body: string) {
  if (!body) return null;
  const normalizedContentType = contentType.toLowerCase();
  if (normalizedContentType.includes("application/json")) {
    return JSON.parse(body);
  }
  if (body.trimStart().startsWith("<")) {
    throw new Error("API returned HTML instead of JSON. Check API routing and service health.");
  }
  throw new Error(`Unexpected API response type (${normalizedContentType || "unknown"}).`);
}

function parseResponseBody(response: Response, body: string) {
  return parseResponseText(response.headers.get("content-type") || "", body);
}

function contentDispositionFilename(response: Response): string | null {
  const header = response.headers.get("content-disposition") || "";
  const utf8Match = header.match(/filename\*=UTF-8''([^;]+)/i);
  if (utf8Match) return decodeURIComponent(utf8Match[1]);
  const plainMatch = header.match(/filename="?([^\";]+)"?/i);
  if (plainMatch) return plainMatch[1];
  return null;
}

async function refreshAccessToken(): Promise<boolean> {
  return refreshSession();
}

export async function apiFetch(path: string, init: RequestInit = {}, allowRefresh = true) {
  const generation = sessionGeneration();
  const headers = new Headers(init.headers || {});
  const method = (init.method || "GET").toUpperCase();
  if (UNSAFE_METHODS.has(method)) referenceQueries.invalidateSnapshots();

  const shouldSetJsonContentType =
    !!init.body &&
    !headers.has("Content-Type") &&
    !(typeof FormData !== "undefined" && init.body instanceof FormData) &&
    !(typeof Blob !== "undefined" && init.body instanceof Blob);
  if (shouldSetJsonContentType) {
    headers.set("Content-Type", "application/json");
  }
  if (UNSAFE_METHODS.has(method) && !headers.has(CSRF_HEADER_NAME)) {
    const csrfToken = getCookieValue(CSRF_COOKIE_NAME);
    if (csrfToken) {
      headers.set(CSRF_HEADER_NAME, csrfToken);
    }
  }

  const response = await boundedFetch(
    `${API_BASE}${path}`,
    { ...init, headers, credentials: "include" },
    DEFAULT_REQUEST_TIMEOUT_MS,
  );
  requireCurrentSession(generation);
  if (response.status === 401 || response.status === 403) referenceQueries.invalidateSnapshots();
  if (response.status === 401) {
    if (allowRefresh && !sessionIsAnonymous()) {
      const refreshed = await refreshAccessToken();
      requireCurrentSession(generation);
      if (refreshed && !sessionIsAnonymous()) {
        return apiFetch(path, init, false);
      }
    }
    handleUnauthorized();
    throw new Error("Unauthorized");
  }
  if (!response.ok) {
    const body = await response.text();
    requireCurrentSession(generation);
    throw new ApiError(errorMessageFromBody(body, response.status, response.headers.get("x-request-id")), response.status, detailCodeFromBody(body));
  }

  const body = await response.text();
  requireCurrentSession(generation);
  if (UNSAFE_METHODS.has(method)) referenceQueries.invalidateSnapshots();
  return parseResponseBody(response, body);
}

export async function apiFetchBlob(
  path: string,
  init: RequestInit = {},
  allowRefresh = true,
): Promise<{
  blob: Blob;
  filename: string | null;
  contentType: string;
  exportTruncated: boolean;
  exportRowCount: number | null;
  exportRowLimit: number | null;
  reportId: string | null;
  reportTruncated: boolean | null;
  reportSchemaVersion: string | null;
}> {
  const generation = sessionGeneration();
  const headers = new Headers(init.headers || {});
  const method = (init.method || "GET").toUpperCase();

  if (UNSAFE_METHODS.has(method) && !headers.has(CSRF_HEADER_NAME)) {
    const csrfToken = getCookieValue(CSRF_COOKIE_NAME);
    if (csrfToken) {
      headers.set(CSRF_HEADER_NAME, csrfToken);
    }
  }

  const response = await boundedFetch(
    `${API_BASE}${path}`,
    { ...init, headers, credentials: "include" },
    BLOB_REQUEST_TIMEOUT_MS,
  );
  requireCurrentSession(generation);
  if (response.status === 401 || response.status === 403) referenceQueries.invalidateSnapshots();
  if (response.status === 401) {
    if (allowRefresh && !sessionIsAnonymous()) {
      const refreshed = await refreshAccessToken();
      requireCurrentSession(generation);
      if (refreshed && !sessionIsAnonymous()) {
        return apiFetchBlob(path, init, false);
      }
    }
    handleUnauthorized();
    throw new Error("Unauthorized");
  }
  if (!response.ok) {
    throw new Error(await responseErrorMessage(response));
  }

  const blob = await response.blob();
  requireCurrentSession(generation);
  return {
    blob,
    filename: contentDispositionFilename(response),
    contentType: response.headers.get("content-type") || "application/octet-stream",
    exportTruncated: response.headers.get("x-export-truncated")?.toLowerCase() === "true",
    exportRowCount: nonNegativeIntegerHeader(response, "x-export-row-count"),
    exportRowLimit: nonNegativeIntegerHeader(response, "x-export-row-limit"),
    reportId: response.headers.get("x-share-sentinel-report-id"),
    reportTruncated: booleanHeader(response, "x-share-sentinel-report-truncated"),
    reportSchemaVersion: response.headers.get("x-share-sentinel-report-schema-version"),
  };
}

function booleanHeader(response: Response, name: string): boolean | null {
  const value = response.headers.get(name)?.toLowerCase();
  return value === "true" ? true : value === "false" ? false : null;
}

function nonNegativeIntegerHeader(response: Response, name: string): number | null {
  const value = response.headers.get(name);
  if (!value || !/^\d+$/.test(value)) return null;
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) ? parsed : null;
}

export type PaginatedFetchLimitReason = "page_limit" | "item_limit" | "time_limit";

export type PaginatedFetchLimits = {
  maxPages: number;
  maxItems: number;
  maxDurationMs: number;
};

export type PaginatedFetchResult<T> = {
  items: T[];
  truncated: boolean;
  limitReason: PaginatedFetchLimitReason | null;
  pagesFetched: number;
};

const DEFAULT_PAGINATED_FETCH_LIMITS: PaginatedFetchLimits = {
  maxPages: 20,
  maxItems: 5_000,
  maxDurationMs: 15_000,
};

function validatePaginationLimits(limits: PaginatedFetchLimits): void {
  for (const [name, value] of Object.entries(limits)) {
    if (!Number.isSafeInteger(value) || value <= 0) {
      throw new Error(`Pagination ${name} must be a positive integer.`);
    }
  }
}

function abortReason(signal: AbortSignal): Error {
  return signal.reason instanceof Error
    ? signal.reason
    : new DOMException("Request cancelled.", "AbortError");
}

export async function apiFetchAllPages<T>(
  buildPath: (cursor: string | null) => string,
  init: RequestInit = {},
  requestedLimits: Partial<PaginatedFetchLimits> = {},
): Promise<PaginatedFetchResult<T>> {
  const generation = sessionGeneration();
  const limits = { ...DEFAULT_PAGINATED_FETCH_LIMITS, ...requestedLimits };
  validatePaginationLimits(limits);

  const items: T[] = [];
  const seenCursors = new Set<string>();
  const callerSignal = init.signal;
  const controller = new AbortController();
  let pagesFetched = 0;
  let cursor: string | null = null;
  let deadlineReached = false;

  const result = (
    truncated: boolean,
    limitReason: PaginatedFetchLimitReason | null,
  ): PaginatedFetchResult<T> => {
    requireCurrentSession(generation);
    return { items, truncated, limitReason, pagesFetched };
  };

  const abortFromCaller = () => controller.abort(callerSignal?.reason);
  if (callerSignal?.aborted) {
    throw abortReason(callerSignal);
  }
  callerSignal?.addEventListener("abort", abortFromCaller, { once: true });
  const deadline = globalThis.setTimeout(() => {
    deadlineReached = true;
    controller.abort(new DOMException("Pagination time limit reached.", "TimeoutError"));
  }, limits.maxDurationMs);

  try {
    while (true) {
      requireCurrentSession(generation);
      if (callerSignal?.aborted) {
        throw abortReason(callerSignal);
      }
      if (deadlineReached) {
        return result(true, "time_limit");
      }
      if (cursor) {
        if (seenCursors.has(cursor)) {
          throw new Error("Pagination cursor repeated unexpectedly.");
        }
        seenCursors.add(cursor);
      }

      let data;
      try {
        const path = buildPath(cursor);
        requireCurrentSession(generation);
        data = await apiFetch(path, { ...init, signal: controller.signal });
        requireCurrentSession(generation);
      } catch (error) {
        requireCurrentSession(generation);
        if (callerSignal?.aborted) {
          throw abortReason(callerSignal);
        }
        if (deadlineReached) {
          return result(true, "time_limit");
        }
        throw error;
      }

      pagesFetched += 1;
      if (!data || !Array.isArray(data.items) || (data.next_cursor != null && typeof data.next_cursor !== "string")) {
        throw new Error("The API returned an invalid paginated response. Retry the read before using these results.");
      }
      const pageItems = data.items as T[];
      const remainingCapacity = limits.maxItems - items.length;
      if (pageItems.length > remainingCapacity) {
        items.push(...pageItems.slice(0, remainingCapacity));
        return result(true, "item_limit");
      }
      items.push(...pageItems);
      cursor = (data?.next_cursor as string | null) || null;
      if (!cursor) {
        return result(false, null);
      }
      if (items.length >= limits.maxItems) {
        return result(true, "item_limit");
      }
      if (pagesFetched >= limits.maxPages) {
        return result(true, "page_limit");
      }
    }
  } finally {
    globalThis.clearTimeout(deadline);
    callerSignal?.removeEventListener("abort", abortFromCaller);
  }
}

export async function apiUploadArtifact(
  path: string,
  artifact: Blob,
  options: {
    method?: "POST" | "PUT" | "PATCH";
    filename: string;
    contentType: "application/json" | "application/x-ndjson" | "application/gzip";
    createOnly?: boolean;
    onProgress?: (loaded: number, total: number) => void;
    signal?: AbortSignal;
  },
) {
  const generation = sessionGeneration();
  const method = options.method || "POST";
  if (
    options.filename.length === 0 ||
    options.filename.length > 255 ||
    options.filename.trim() !== options.filename ||
    /[\\/\x00-\x1f\x7f]/.test(options.filename)
  ) {
    throw new Error("Artifact transport filename is invalid.");
  }

  async function uploadOnce(allowRefresh: boolean): Promise<unknown> {
    const csrfToken = UNSAFE_METHODS.has(method) ? getCookieValue(CSRF_COOKIE_NAME) : null;

    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      let settled = false;

      const cleanup = () => options.signal?.removeEventListener("abort", abortUpload);
      const rejectOnce = (error: Error) => {
        if (settled) return;
        settled = true;
        cleanup();
        reject(error);
      };
      const resolveOnce = (value: unknown) => {
        if (settled) return;
        settled = true;
        cleanup();
        resolve(value);
      };
      const abortUpload = () => {
        if (settled) return;
        if (xhr.readyState === XMLHttpRequest.UNSENT || xhr.readyState === XMLHttpRequest.DONE) {
          rejectOnce(new DOMException("Upload cancelled.", "AbortError"));
        } else {
          xhr.abort();
        }
      };

      xhr.onabort = () => rejectOnce(new DOMException("Upload cancelled.", "AbortError"));
      options.signal?.addEventListener("abort", abortUpload, { once: true });
      if (options.signal?.aborted) {
        abortUpload();
        return;
      }

      xhr.open(method, `${API_BASE}${path}`);
      if (options.signal?.aborted) {
        abortUpload();
        return;
      }
      xhr.withCredentials = true;
      xhr.timeout = UPLOAD_TIMEOUT_MS;
      if (csrfToken) {
        xhr.setRequestHeader(CSRF_HEADER_NAME, csrfToken);
      }
      xhr.setRequestHeader("Content-Type", options.contentType);
      xhr.setRequestHeader("X-Artifact-Filename", options.filename);
      if (options.createOnly) xhr.setRequestHeader("If-None-Match", "*");

      xhr.upload.onprogress = (event) => {
        options.onProgress?.(event.loaded, event.lengthComputable ? event.total : 0);
      };

      xhr.onerror = () =>
        rejectOnce(
          new Error(
            "Network error during upload. Delivery status is unknown; inspect the created run before retrying or deleting it.",
          ),
        );
      xhr.ontimeout = () =>
        rejectOnce(
          new Error(
            "Upload timed out after 4 hours. Delivery status is unknown; inspect the run before retrying or deleting it.",
          ),
        );
      xhr.onload = async () => {
        if (generation !== sessionGeneration()) {
          rejectOnce(sessionChangedError());
          return;
        }
        if (xhr.status === 401 || xhr.status === 403) referenceQueries.invalidateSnapshots();
        if (xhr.status === 401) {
          if (allowRefresh && !sessionIsAnonymous()) {
            let refreshed = false;
            try {
              refreshed = await refreshAccessToken();
            } catch (error) {
              rejectOnce(error instanceof Error ? error : new Error("Session refresh failed during upload."));
              return;
            }
            if (generation !== sessionGeneration()) {
              rejectOnce(sessionChangedError());
              return;
            }
            if (refreshed && !sessionIsAnonymous()) {
              if (options.signal?.aborted) {
                rejectOnce(new DOMException("Upload cancelled.", "AbortError"));
                return;
              }
              try {
                resolveOnce(await uploadOnce(false));
              } catch (error) {
                rejectOnce(error instanceof Error ? error : new Error("Upload retry failed."));
              }
              return;
            }
          }
          handleUnauthorized();
          rejectOnce(new Error("Unauthorized"));
          return;
        }

        if (xhr.status < 200 || xhr.status >= 300) {
          rejectOnce(
            new ApiError(
              errorMessageFromBody(xhr.responseText || "", xhr.status, xhr.getResponseHeader("x-request-id")),
              xhr.status,
            ),
          );
          return;
        }

        try {
          resolveOnce(parseResponseText(xhr.getResponseHeader("content-type") || "", xhr.responseText || ""));
        } catch (error) {
          rejectOnce(error instanceof Error ? error : new Error("Failed to parse upload response."));
        }
      };

      xhr.send(artifact);
    });
  }

  return uploadOnce(true);
}

function getCookieValue(name: string): string | null {
  if (typeof document === "undefined") return null;
  const prefix = `${name}=`;
  const parts = document.cookie.split(";");
  for (const part of parts) {
    const trimmed = part.trim();
    if (trimmed.startsWith(prefix)) {
      return decodeURIComponent(trimmed.slice(prefix.length));
    }
  }
  return null;
}
