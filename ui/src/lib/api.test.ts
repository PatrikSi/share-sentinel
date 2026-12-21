import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, apiFetch, apiFetchAllPages, apiFetchBlob, apiUploadArtifact } from "@/lib/api";
import { API_BASE } from "@/lib/runtime-config";
import { referenceQueries } from "@/lib/reference-query";
import { sessionGeneration } from "@/lib/auth";
import { bootstrapSession, markSessionAnonymous, markSessionAuthenticated, resetSession, type SessionUser } from "@/lib/auth";

afterEach(() => {
  resetSession();
  vi.unstubAllGlobals();
});

const sessionUser: SessionUser = {
  id: "synthetic-user", email: "synthetic@example.com", is_active: true, is_sysadmin: false,
  is_approved: true, approved_at: null, approved_by_user_id: null, ui_theme: "system",
};

function captureLoginRedirects() {
  const redirects: string[] = [];
  vi.stubGlobal("window", { location: {
    pathname: "/account", search: "", hash: "",
    set href(value: string) { redirects.push(value); },
  } });
  return redirects;
}

describe("Late unauthorized responses after confirmed sign-out", () => {
  it.each([200, 401])("rejects an earlier admin response after same-user demotion without replay or sign-out (%s)", async (status) => {
    markSessionAuthenticated({ ...sessionUser, is_sysadmin: true });
    let respond!: (value: Response) => void;
    const fetchMock = vi.fn(() => new Promise<Response>((resolve) => { respond = resolve; }));
    vi.stubGlobal("fetch", fetchMock);
    const pending = apiFetch("/settings/admin-read").catch((error: unknown) => error);
    markSessionAuthenticated({ ...sessionUser, is_sysadmin: false });
    respond(new Response("{}", { status, headers: { "content-type": "application/json" } }));
    expect(await pending).toMatchObject({ message: expect.stringContaining("browser session changed") });
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(await bootstrapSession()).toMatchObject({ status: "authenticated", user: { id: sessionUser.id, is_sysadmin: false } });
  });

  it("rejects a paginated collection when login changes between pages instead of issuing a page under the new user", async () => {
    markSessionAuthenticated(sessionUser);
    let page = 0;
    const fetchMock = vi.fn(async () => {
      page += 1;
      return new Response(JSON.stringify({ items: [page === 1 ? "User A evidence" : "User B evidence"], next_cursor: page === 1 ? "second-page" : null }), {
        headers: { "content-type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    const pending = apiFetchAllPages<string>((cursor) => {
      if (cursor) {
        // Controlled boundary between the completed page and the next request.
        markSessionAnonymous();
        markSessionAuthenticated({ ...sessionUser, id: "second-user" });
      }
      return cursor ? `/evidence?cursor=${cursor}` : "/evidence";
    });
    await expect(pending).rejects.toThrow("browser session changed");
    expect(fetchMock).toHaveBeenCalledOnce();
    expect((await bootstrapSession()).user?.id).toBe("second-user");
  });

  it.each([apiFetch, apiFetchBlob])("does not refresh or reload after an already-anonymous transition", async (request) => {
    const redirects = captureLoginRedirects();
    markSessionAuthenticated(sessionUser);
    let respond!: (value: Response) => void;
    const fetchMock = vi.fn().mockImplementationOnce(() => new Promise((resolve) => { respond = resolve; }))
      .mockImplementation(async () => new Response("{}", { status: 401 }));
    vi.stubGlobal("fetch", fetchMock);
    const pending = request("/late-background-read").catch((error: unknown) => error);
    markSessionAnonymous("sessions_revoked");
    respond(new Response("{}", { status: 401 }));
    expect(await pending).toMatchObject({ message: expect.stringContaining("browser session changed") });
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(redirects).toEqual([]);
  });

  it.each([apiFetch, apiFetchBlob])("does not replay a request when sign-out occurs during refresh", async (request) => {
    const redirects = captureLoginRedirects();
    markSessionAuthenticated(sessionUser);
    let completeRefresh!: (value: Response) => void;
    let refreshing!: () => void;
    const refreshStarted = new Promise<void>((resolve) => { refreshing = resolve; });
    const fetchMock = vi.fn().mockImplementationOnce(async () => new Response("{}", { status: 401 }))
      .mockImplementationOnce(() => { refreshing(); return new Promise((resolve) => { completeRefresh = resolve; }); });
    vi.stubGlobal("fetch", fetchMock);
    const pending = request("/late-background-read").catch((error: unknown) => error);
    await refreshStarted;
    markSessionAnonymous("password_changed");
    completeRefresh(new Response("{}", { status: 200 }));
    expect(await pending).toMatchObject({ message: expect.stringContaining("browser session changed") });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(redirects).toEqual([]);
  });

  it.each([apiFetch, apiFetchBlob])("does not replay an old operation or sign out a newly authenticated identity", async (request) => {
    const redirects = captureLoginRedirects();
    markSessionAuthenticated(sessionUser);
    let respond!: (value: Response) => void;
    const fetchMock = vi.fn().mockImplementationOnce(() => new Promise((resolve) => { respond = resolve; }))
      .mockImplementation(async () => new Response("{}", { status: 401 }));
    vi.stubGlobal("fetch", fetchMock);
    const pending = request("/prior-identity-operation", { method: "PATCH", body: "{}" }).catch((error: unknown) => error);
    markSessionAnonymous();
    markSessionAuthenticated({ ...sessionUser, id: "second-user", email: "second@example.com" });
    respond(new Response("{}", { status: 401 }));
    expect(await pending).toMatchObject({ message: expect.stringContaining("browser session changed") });
    expect(fetchMock).toHaveBeenCalledOnce();
    expect((await bootstrapSession()).user?.id).toBe("second-user");
    expect(redirects).toEqual([]);
  });

  it.each([apiFetch, apiFetchBlob])("rejects responses from an earlier login even when the same user signs in again", async (request) => {
    const redirects = captureLoginRedirects();
    markSessionAuthenticated(sessionUser);
    let respond!: (value: Response) => void;
    vi.stubGlobal("fetch", vi.fn(() => new Promise((resolve) => { respond = resolve; })));
    const pending = request("/prior-login-read").catch((error: unknown) => error);
    markSessionAnonymous();
    markSessionAuthenticated(sessionUser);
    respond(new Response("{}", { headers: { "content-type": "application/json" } }));
    expect(await pending).toMatchObject({ message: expect.stringContaining("browser session changed") });
    expect((await bootstrapSession()).user?.id).toBe(sessionUser.id);
    expect(redirects).toEqual([]);
  });

  it.each([apiFetch, apiFetchBlob])("does not replay an operation if a different user signs in while its refresh is pending", async (request) => {
    const redirects = captureLoginRedirects();
    markSessionAuthenticated(sessionUser);
    let completeRefresh!: (value: Response) => void;
    let refreshing!: () => void;
    const started = new Promise<void>((resolve) => { refreshing = resolve; });
    const fetchMock = vi.fn().mockImplementationOnce(async () => new Response("{}", { status: 401 }))
      .mockImplementationOnce(() => { refreshing(); return new Promise((resolve) => { completeRefresh = resolve; }); });
    vi.stubGlobal("fetch", fetchMock);
    const pending = request("/prior-user-operation", { method: "PATCH", body: "{}" }).catch((error: unknown) => error);
    await started;
    markSessionAnonymous();
    markSessionAuthenticated({ ...sessionUser, id: "second-user" });
    completeRefresh(new Response("{}"));
    expect(await pending).toMatchObject({ message: expect.stringContaining("browser session changed") });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect((await bootstrapSession()).user?.id).toBe("second-user");
    expect(redirects).toEqual([]);
  });
});

describe("apiFetch HTTP errors", () => {
  it.each([401, 403])("evicts retained reference snapshots when another resource denies access (%s)", async (status) => {
    markSessionAuthenticated(sessionUser);
    referenceQueries.activateProject("project-a");
    const scope = { subjectId: sessionUser.id, generation: sessionGeneration(), projectId: "project-a", kind: "finding-policy-catalog" as const, parameters: "", snapshot: "current-catalog", schema: 1 };
    await referenceQueries.request(scope, async () => ["descriptive policy"]);
    expect(referenceQueries.snapshot(scope)).not.toBeNull();
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "Project access denied" }), { status, headers: { "content-type": "application/json" } })));
    await expect(apiFetch("/projects/project-a/inventory/items", {}, false)).rejects.toThrow();
    expect(referenceQueries.snapshot(scope)).toBeNull();
  });

  it.each([{}, { items: "invalid" }, { items: [], next_cursor: 42 }])("rejects malformed paginated data instead of treating it as an empty complete collection", async (body) => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } })));
    await expect(apiFetchAllPages(() => "/settings/users")).rejects.toThrow("invalid paginated response");
  });
  it.each([404, 409, 412, 503])("retains status %s and the server's actionable message", async (status) => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "Inspect the existing run." }), {
      status,
      headers: { "content-type": "application/json", "x-request-id": "request-id" },
    })));

    const error = await apiFetch("/projects/p/runs/r").catch((reason: unknown) => reason);

    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status });
    expect((error as ApiError).message).toContain("Inspect the existing run.");
    expect((error as ApiError).message).toContain("request-id");
  });

  it("preserves a network failure without presenting it as a missing run", async () => {
    const networkError = new TypeError("Failed to fetch");
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(networkError));

    const error = await apiFetch("/projects/p/runs/r").catch((reason: unknown) => reason);
    expect(error).toBeInstanceOf(TypeError);
    expect(error).not.toBeInstanceOf(ApiError);
    expect((error as Error).message).toContain("Check your connection");
  });

  it("retains only the bounded semantic detail code beside the safe error message", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({
      detail: { code: "IDENTITY_CURSOR_INVALID", message: "Reload this identity list.", input: "SYNTHETIC_PRIVATE_INPUT" },
      error: { code: "bad_request" },
    }), { status: 400, headers: { "content-type": "application/json" } })));
    const error = await apiFetch("/projects/p/runs/r/identity-snapshots").catch((reason: unknown) => reason);
    expect(error).toMatchObject({ status: 400, detailCode: "IDENTITY_CURSOR_INVALID" });
    expect(error.message).toContain("Reload this identity list.");
    expect(JSON.stringify(error)).not.toContain("SYNTHETIC_PRIVATE_INPUT");
  });

  it.each(["invalid code with private text", "X".repeat(97), 42, null])("does not promote malformed semantic code %s into structured client state", async (code) => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: { code, message: "Request unavailable." } }), { status: 409, headers: { "content-type": "application/json" } })));
    const error = await apiFetch("/projects/p/runs/r/identity-snapshots").catch((reason: unknown) => reason);
    expect(error).toMatchObject({ status: 409, detailCode: null });
  });
});

class MockUploadRequest {
  static readonly UNSENT = 0;
  static readonly DONE = 4;
  static requests: MockUploadRequest[] = [];

  readyState = MockUploadRequest.UNSENT;
  withCredentials = false;
  timeout = 0;
  status = 0;
  responseText = "";
  requestHeaders = new Headers();
  responseHeaders = new Headers();
  upload = { onprogress: null as ((event: ProgressEvent) => void) | null };
  onload: (() => void) | null = null;
  onerror: (() => void) | null = null;
  ontimeout: (() => void) | null = null;
  onabort: (() => void) | null = null;

  constructor() {
    MockUploadRequest.requests.push(this);
  }

  open = vi.fn((_method: string, _url: string) => { this.readyState = 1; });
  setRequestHeader = vi.fn((name: string, value: string) => { this.requestHeaders.set(name, value); });
  getResponseHeader = (name: string) => this.responseHeaders.get(name);
  send = vi.fn((_artifact: Blob) => {});
  abort = vi.fn(() => { this.readyState = MockUploadRequest.DONE; this.onabort?.(); });

  respond(status: number, body: unknown) {
    this.status = status;
    this.responseText = JSON.stringify(body);
    this.responseHeaders.set("content-type", "application/json");
    this.readyState = MockUploadRequest.DONE;
    this.onload?.();
  }
}

function mockArtifactTransport() {
  MockUploadRequest.requests = [];
  vi.stubGlobal("XMLHttpRequest", MockUploadRequest);
}

describe("apiUploadArtifact create-only transport", () => {
  it("does not refresh or reload for a late unauthorized upload after confirmed sign-out", async () => {
    const redirects = captureLoginRedirects();
    markSessionAuthenticated(sessionUser);
    mockArtifactTransport();
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const pending = apiUploadArtifact("/projects/p/runs/r/artifact", new Blob(["{}"]), {
      filename: "artifact.json", contentType: "application/json", createOnly: true,
    }).catch((error: unknown) => error);
    markSessionAnonymous("sessions_revoked");
    MockUploadRequest.requests[0].respond(401, {});
    expect(await pending).toMatchObject({ message: expect.stringContaining("browser session changed") });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(redirects).toEqual([]);
  });

  it.each(["second-user", sessionUser.id])("does not replay an old upload or sign out a later login for %s", async (id) => {
    const redirects = captureLoginRedirects();
    markSessionAuthenticated(sessionUser);
    mockArtifactTransport();
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const pending = apiUploadArtifact("/projects/p/runs/r/artifact", new Blob(["{}"]), {
      filename: "artifact.json", contentType: "application/json", createOnly: true,
    }).catch((error: unknown) => error);
    markSessionAnonymous();
    markSessionAuthenticated({ ...sessionUser, id });
    MockUploadRequest.requests[0].respond(401, {});
    expect(await pending).toMatchObject({ message: expect.stringContaining("browser session changed") });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(MockUploadRequest.requests).toHaveLength(1);
    expect((await bootstrapSession()).user?.id).toBe(id);
    expect(redirects).toEqual([]);
  });

  it("does not replay an upload when another user signs in during token refresh", async () => {
    const redirects = captureLoginRedirects();
    markSessionAuthenticated(sessionUser);
    mockArtifactTransport();
    let completeRefresh!: (value: Response) => void;
    let refreshing!: () => void;
    const started = new Promise<void>((resolve) => { refreshing = resolve; });
    vi.stubGlobal("fetch", vi.fn(() => { refreshing(); return new Promise((resolve) => { completeRefresh = resolve; }); }));
    const pending = apiUploadArtifact("/projects/p/runs/r/artifact", new Blob(["{}"]), {
      filename: "artifact.json", contentType: "application/json", createOnly: true,
    }).catch((error: unknown) => error);
    MockUploadRequest.requests[0].respond(401, {});
    await started;
    markSessionAnonymous();
    markSessionAuthenticated({ ...sessionUser, id: "second-user" });
    completeRefresh(new Response("{}"));
    expect(await pending).toMatchObject({ message: expect.stringContaining("browser session changed") });
    expect(MockUploadRequest.requests).toHaveLength(1);
    expect((await bootstrapSession()).user?.id).toBe("second-user");
    expect(redirects).toEqual([]);
  });

  it.each([
    { createOnly: true, expectedHeader: "*" },
    { createOnly: undefined, expectedHeader: null },
    { createOnly: false, expectedHeader: null },
  ])("uses If-None-Match=$expectedHeader for createOnly=$createOnly", async ({ createOnly, expectedHeader }) => {
    mockArtifactTransport();
    const artifact = new Blob(['{"type":"run_meta"}\n']);
    const path = "/projects/p/runs/r/artifact";
    const pending = apiUploadArtifact(path, artifact, {
      filename: "artifact.ndjson",
      contentType: "application/x-ndjson",
      ...(createOnly === undefined ? {} : { createOnly }),
    });
    const request = MockUploadRequest.requests[0];

    expect(request.open).toHaveBeenCalledWith("POST", `${API_BASE}${path}`);
    expect(request.requestHeaders.get("If-None-Match")).toBe(expectedHeader);
    expect(request.requestHeaders.get("X-Artifact-Filename")).toBe("artifact.ndjson");
    expect(request.requestHeaders.get("Content-Type")).toBe("application/x-ndjson");
    expect(request.send).toHaveBeenCalledWith(artifact);
    expect(request.withCredentials).toBe(true);

    request.respond(200, { ok: true, queued: false });
    await expect(pending).resolves.toEqual({ ok: true, queued: false });
    expect(MockUploadRequest.requests).toHaveLength(1);
  });

  it("retains a rejected create-only upload's 412 without resending the artifact", async () => {
    mockArtifactTransport();
    const pending = apiUploadArtifact("/projects/p/runs/r/artifact", new Blob(["{}"]), {
      filename: "artifact.json", contentType: "application/json", createOnly: true,
    });
    MockUploadRequest.requests[0].respond(412, { detail: "run already has an uploaded artifact" });

    const error = await pending.catch((reason: unknown) => reason);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 412, message: "run already has an uploaded artifact" });
    expect(MockUploadRequest.requests).toHaveLength(1);
  });

  it("aborts an active create-only request and preserves cancellation semantics", async () => {
    mockArtifactTransport();
    const controller = new AbortController();
    const pending = apiUploadArtifact("/projects/p/runs/r/artifact", new Blob(["{}"]), {
      filename: "artifact.json", contentType: "application/json", createOnly: true, signal: controller.signal,
    });
    controller.abort();

    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    expect(MockUploadRequest.requests[0].abort).toHaveBeenCalledOnce();
    expect(MockUploadRequest.requests).toHaveLength(1);
  });
});

describe("apiFetchBlob export metadata", () => {
  it.each([["true", true], ["false", false], ["unknown", null], [null, null]])("preserves report truncation evidence for %s", async (header, expected) => {
    const headers = new Headers({ "content-type": "application/json", "x-share-sentinel-report-id": "report-id", "x-share-sentinel-report-schema-version": "1" });
    if (typeof header === "string") headers.set("x-share-sentinel-report-truncated", header);
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 200, headers })));
    const result = await apiFetchBlob("/projects/p/comparisons/c/report?format=json");
    expect(result.reportTruncated).toBe(expected);
    expect(result.reportId).toBe("report-id");
    expect(result.reportSchemaVersion).toBe("1");
  });

  it("exposes bounded-export response headers to callers", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("audit-data", {
      status: 200,
      headers: {
        "content-disposition": "attachment; filename=events.csv",
        "content-type": "text/csv",
        "x-export-row-count": "5000",
        "x-export-row-limit": "5000",
        "x-export-truncated": "true",
      },
    })));

    const result = await apiFetchBlob("/settings/audit/export");

    expect(result.filename).toBe("events.csv");
    expect(result.exportTruncated).toBe(true);
    expect(result.exportRowCount).toBe(5000);
    expect(result.exportRowLimit).toBe(5000);
  });

  it("does not infer truncation from absent or malformed headers", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("audit-data", {
      status: 200,
      headers: {
        "x-export-row-count": "5000rows",
        "x-export-row-limit": "-1",
      },
    })));

    const result = await apiFetchBlob("/settings/audit/export");

    expect(result.exportTruncated).toBe(false);
    expect(result.exportRowCount).toBeNull();
    expect(result.exportRowLimit).toBeNull();
  });
});
