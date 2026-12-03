import { afterEach, describe, expect, it, vi } from "vitest";

import { boundedFetch, errorMessageFromBody } from "@/lib/bounded-fetch";

afterEach(() => { vi.unstubAllGlobals(); });

describe("API problem detail presentation", () => {
  it("identifies invalid fields without rendering submitted secrets or validation context", () => {
    const message = errorMessageFromBody(JSON.stringify({
      detail: [{ loc: ["body", "password"], msg: "String should have at least 12 characters", input: "private-value", ctx: { token: "private-context" } }],
      error: { message: "Request validation failed", request_id: "validation-123" },
    }), 422);
    expect(message).toContain("password: String should have at least 12 characters");
    expect(message).toContain("validation-123");
    expect(message).not.toContain("private-value");
    expect(message).not.toContain("private-context");
  });

  it.each(["POST", "PATCH", "DELETE"])("does not describe a failed %s connection as a confirmed rejection", async (method) => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    await expect(boundedFetch("/api/change", { method })).rejects.toThrow(`The server may have completed the ${method} request`);
  });

  it("preserves actionable structured conflict messages", () => {
    const message = errorMessageFromBody(JSON.stringify({
      detail: {
        code: "FINDING_REVISION_CONFLICT",
        message: "The finding changed after it was loaded; refresh and retry.",
        current_revision: 7,
      },
    }), 409, "request-123");

    expect(message).toContain("changed after it was loaded");
    expect(message).toContain("FINDING_REVISION_CONFLICT");
    expect(message).toContain("request-123");
  });

  it("preserves atomic bulk revision conflict guidance", () => {
    const message = errorMessageFromBody(JSON.stringify({
      detail: {
        code: "FINDING_BULK_REVISION_CONFLICT",
        message: "One or more findings changed after they were loaded; refresh and retry.",
        conflicts: [{ finding_id: "finding-a", current_revision: 4 }],
      },
    }), 409);

    expect(message).toContain("changed after they were loaded");
    expect(message).toContain("FINDING_BULK_REVISION_CONFLICT");
    expect(message).not.toContain("finding-a");
  });

  it.each([
    [409, "MONITORING_RUN_SUPERSEDED", "newer successful snapshot"],
    [429, "MONITORING_RETRY_RATE_LIMITED", "wait before retrying"],
    [409, "COMPARISON_FINDINGS_NOT_RETRYABLE", "completed comparison"],
  ])("preserves actionable monitoring recovery errors without serializing extra detail", (status, code, guidance) => {
    const message = errorMessageFromBody(JSON.stringify({
      detail: {
        code,
        message: `Recovery blocked: ${guidance}.`,
        superseding_run_id: "run-safe-reference",
        internal_error: "Bearer must-never-render",
      },
    }), status);

    expect(message).toContain(code);
    expect(message).toContain(guidance);
    expect(message).not.toContain("run-safe-reference");
    expect(message).not.toContain("must-never-render");
  });
});
