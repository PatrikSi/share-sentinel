import { afterEach, describe, expect, it, vi } from "vitest";

import { apiFetchBlob } from "@/lib/api";

afterEach(() => {
  vi.unstubAllGlobals();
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
