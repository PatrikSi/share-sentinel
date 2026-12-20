import { describe, expect, it } from "vitest";
import {
  policyConfigurationResponse,
  policyHistoryResponse,
  policyOverrides,
  policyPreviewResponse,
  policyProvenance,
} from "@/lib/policy-configuration";
import {
  configurationFixture,
  historyFixture,
  previewFixture,
  provenanceFixture,
} from "@/test/policy-fixtures";

describe("bounded project policy contracts", () => {
  it("projects public known fields and rejects duplicate or unsupported settings rather than substituting defaults", () => {
    const raw = {
      ...configurationFixture(),
      unexpected_secret: "discard-this",
      policies: configurationFixture().policies.map((policy) => ({
        ...policy,
        unknown_private_field: "discard-this",
      })),
    };
    expect(JSON.stringify(policyConfigurationResponse(raw))).not.toContain("discard-this");
    const duplicate = configurationFixture();
    duplicate.policies[6] = duplicate.policies[0];
    expect(() => policyConfigurationResponse(duplicate)).toThrow(/invalid or unsupported/);
    const unsupported = configurationFixture();
    unsupported.policies[0].thresholds = { invented_threshold: 2 };
    expect(() => policyConfigurationResponse(unsupported)).toThrow();
    const threshold = configurationFixture();
    threshold.policies[2].thresholds.minimum_allowed_capabilities = 7;
    expect(() => policyConfigurationResponse(threshold)).toThrow();
  });
  it("builds bounded partial overrides without changing the confirmed revision or unrelated policies", () => {
    const original = configurationFixture().policies,
      draft = structuredClone(original);
    draft[0].enabled = false;
    draft[2].severity = "critical";
    draft[2].thresholds.minimum_allowed_capabilities = 3;
    expect(policyOverrides(original, draft)).toEqual([
      { id: original[0].id, enabled: false },
      { id: original[2].id, severity: "critical", thresholds: { minimum_allowed_capabilities: 3 } },
    ]);
    expect(original[0].enabled).toBe(true);
    expect(original[2].thresholds.minimum_allowed_capabilities).toBe(1);
  });
  it("rejects complete-coverage claims, oversized previews and unordered history", () => {
    expect(policyPreviewResponse(previewFixture()).coverage.complete).toBe(false);
    expect(() =>
      policyPreviewResponse({
        ...previewFixture(),
        coverage: { ...previewFixture().coverage, complete: true },
      }),
    ).toThrow();
    expect(() =>
      policyPreviewResponse({
        ...previewFixture(),
        coverage: { ...previewFixture().coverage, examined: 201 },
      }),
    ).toThrow();
    expect(() =>
      policyHistoryResponse({ ...historyFixture(), items: historyFixture().items.reverse() }),
    ).toThrow();
    expect(() =>
      policyHistoryResponse({ ...historyFixture(), items: Array(51).fill(historyFixture().items[0]) }),
    ).toThrow();
    expect(policyProvenance({ ...provenanceFixture(), catalogue_version: 2 })).toBeNull();
  });
});
