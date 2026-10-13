import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError, apiFetch, apiFetchBlob, apiUploadArtifact } from "@/lib/api";
import { API_BASE } from "@/lib/runtime-config";

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("apiFetch HTTP errors", () => {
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

    await expect(apiFetch("/projects/p/runs/r")).rejects.toBe(networkError);
    expect(networkError).not.toBeInstanceOf(ApiError);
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
