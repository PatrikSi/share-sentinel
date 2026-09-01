import { describe, expect, it } from "vitest";

import { oidcErrorMessage } from "@/pages/login-page";

describe("OIDC login errors", () => {
  it("turns stable error codes into actionable messages without exposing provider details", () => {
    expect(oidcErrorMessage("expired_state")).toContain("expired");
    expect(oidcErrorMessage("provisioning_disabled")).toContain("administrator");
    expect(oidcErrorMessage("provider_busy")).toContain("capacity");
    expect(oidcErrorMessage("unknown-provider-detail")).toBe(
      "Single sign-on could not be completed. Start sign-in again or contact an administrator.",
    );
  });

  it("does not show an error when the callback supplied none", () => {
    expect(oidcErrorMessage(null)).toBeNull();
  });
});
