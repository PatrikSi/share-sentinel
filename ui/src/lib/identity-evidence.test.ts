import { describe, expect, it } from "vitest";
import { ApiError } from "@/lib/api";
import {
  identityEdges,
  identityExplanation,
  identityNodes,
  identityPaths,
  identityReadFailure,
  identitySnapshots,
} from "@/lib/identity-evidence";
import {
  edgePageFixture,
  IDENTITY_GROUP,
  IDENTITY_SUBJECT,
  identityExplanationFixture,
  identityScope,
  membershipPathsFixture,
  nodePageFixture,
  snapshotListFixture,
} from "@/test/identity-fixtures";

describe("bounded run-owned identity response contracts", () => {
  it("keeps expected ingestion pending informational and preserves bounded request correlation", () => {
    const failure = identityReadFailure(
      new ApiError("Wait (Request ID: synthetic-request-id)", 409, "IDENTITY_INGEST_PENDING"),
    );
    expect(failure.tone).toBe("info");
    expect(failure.message).toContain("Request ID: synthetic-request-id");
    expect(identityReadFailure(new ApiError("Invalid", 503, "IDENTITY_EVIDENCE_INVALID")).tone).toBe(
      "error",
    );
  });
  it("accepts all five scoped response shapes and keeps effective decision unknown", () => {
    expect(identitySnapshots(snapshotListFixture(), identityScope).items).toHaveLength(1);
    expect(identityNodes(nodePageFixture(), identityScope).items).toHaveLength(2);
    expect(identityEdges(edgePageFixture(), identityScope).items).toHaveLength(1);
    expect(
      identityPaths(membershipPathsFixture(), identityScope, IDENTITY_SUBJECT, IDENTITY_GROUP)
        .effective_decision,
    ).toBe("unknown");
    expect(
      identityExplanation(identityExplanationFixture(), identityScope, IDENTITY_SUBJECT, 7)
        .effective_decision,
    ).toBe("unknown");
  });
  it.each(["project_id", "run_id", "contract", "schema_version", "run_status"])(
    "rejects a mismatched %s envelope instead of displaying foreign data",
    (field) => {
      const body = { ...snapshotListFixture(), [field]: "different" };
      expect(() => identitySnapshots(body, identityScope)).toThrow("Reload this evidence scope");
    },
  );
  it.each(["snapshotId", "digest"])("rejects a changed %s on a paged/detail response", (field) => {
    expect(() => identityNodes(nodePageFixture(), { ...identityScope, [field]: "different" })).toThrow();
  });
  it("rejects malformed/unbounded pages and metadata rather than treating them as empty", () => {
    expect(() =>
      identitySnapshots({ ...snapshotListFixture(), items: "invalid" }, identityScope),
    ).toThrow();
    const body = nodePageFixture();
    expect(() =>
      identityNodes({ ...body, items: Array(201).fill(body.items[0]) }, identityScope),
    ).toThrow();
    expect(() => identityNodes({ ...body, next_cursor: 42 }, identityScope)).toThrow();
    expect(() =>
      identityNodes(
        { ...body, snapshot: { ...body.snapshot, provenance: { a: { b: { c: { d: true } } } } } },
        identityScope,
      ),
    ).toThrow();
    expect(() =>
      identityNodes({ ...body, snapshot: { ...body.snapshot, node_count: NaN } }, identityScope),
    ).toThrow();
  });
  it("keeps supported empty/unknown evidence distinct from a missing response", () => {
    const body = snapshotListFixture();
    expect(
      identitySnapshots({ ...body, items: [], coverage_state: "not_assessed" }, identityScope)
        .coverage_state,
    ).toBe("not_assessed");
    expect(() => identitySnapshots({}, identityScope)).toThrow();
  });
  it("requires actual ordered nonzero-edge historical paths with matching stable identities", () => {
    const body = membershipPathsFixture();
    expect(() =>
      identityPaths(
        { ...body, effective_decision: "allow" },
        identityScope,
        IDENTITY_SUBJECT,
        IDENTITY_GROUP,
      ),
    ).toThrow();
    expect(() =>
      identityPaths(
        {
          ...body,
          paths: [
            { ...body.paths[0], edges: [{ ...body.paths[0].edges[0], member_key: IDENTITY_GROUP }] },
          ],
        },
        identityScope,
        IDENTITY_SUBJECT,
        IDENTITY_GROUP,
      ),
    ).toThrow();
    expect(() =>
      identityPaths({ ...body, paths: [] }, identityScope, IDENTITY_SUBJECT, IDENTITY_GROUP),
    ).toThrow();
    expect(() =>
      identityPaths(
        { ...body, historical_observation_only: false },
        identityScope,
        IDENTITY_SUBJECT,
        IDENTITY_GROUP,
      ),
    ).toThrow();
  });
  it("accepts stale/partial absent-path uncertainty without turning it into nonmembership", () => {
    const body = membershipPathsFixture();
    const result = identityPaths(
      {
        ...body,
        snapshot: { ...body.snapshot, freshness: "stale", state: "partial" },
        state: "unknown",
        paths: [],
      },
      identityScope,
      IDENTITY_SUBJECT,
      IDENTITY_GROUP,
    );
    expect(result.state).toBe("unknown");
    expect(result.effective_decision).toBe("unknown");
  });
  it("rejects foreign subjects/resources or unbounded permission/path references", () => {
    const body = identityExplanationFixture();
    expect(() => identityExplanation(body, identityScope, IDENTITY_GROUP, 7)).toThrow();
    expect(() => identityExplanation(body, identityScope, IDENTITY_SUBJECT, 99)).toThrow();
    expect(() =>
      identityExplanation(
        { ...body, bindings: [{ ...body.bindings[0], path_indices: [1] }] },
        identityScope,
        IDENTITY_SUBJECT,
        7,
      ),
    ).toThrow();
    expect(() =>
      identityExplanation(
        { ...body, direct_entries: Array(201).fill(body.direct_entries[0]) },
        identityScope,
        IDENTITY_SUBJECT,
        7,
      ),
    ).toThrow();
    expect(() =>
      identityExplanation({ ...body, effective_decision: "deny" }, identityScope, IDENTITY_SUBJECT, 7),
    ).toThrow();
  });
  it.each([
    "IDENTITY_INGEST_PENDING",
    "IDENTITY_SNAPSHOT_NOT_FINALIZED",
    "IDENTITY_CONTRACT_UNSUPPORTED",
    "IDENTITY_EVIDENCE_CHANGED",
    "IDENTITY_CURSOR_INVALID",
    "IDENTITY_EVIDENCE_INVALID",
    "IDENTITY_RESPONSE_LIMIT",
  ])("presents %s as explicit reload/unavailable state", (code) => {
    const failure = identityReadFailure(new ApiError("Safe server message", 409, code));
    expect(failure.reload).toBe(true);
    expect(failure.title).not.toBe("Identity evidence unavailable");
  });
});
