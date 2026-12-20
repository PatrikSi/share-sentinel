import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { PolicyConfigurationProvenance } from "@/components/policy-configuration-provenance";
import { provenanceFixture } from "@/test/policy-fixtures";

describe("historical applied policy configuration", () => {
  it("distinguishes immutable configuration revision from rule/catalogue versions and current project settings", () => {
    render(
      <MemoryRouter>
        <PolicyConfigurationProvenance
          evidence={{ policy_configuration: provenanceFixture() }}
          projectId="project-a"
        />
      </MemoryRouter>,
    );
    expect(screen.getByText("7", { selector: "strong" })).toBeInTheDocument();
    expect(screen.getByText(/catalogue version 1 · rule version 1/)).toBeInTheDocument();
    expect(screen.getByText(/minimum observed capabilities 2/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open current project policy settings" })).toHaveAttribute(
      "href",
      "/projects/project-a/policies",
    );
  });
  it("labels missing legacy provenance separately from malformed or unavailable provenance", () => {
    const view = render(
      <MemoryRouter>
        <PolicyConfigurationProvenance compact evidence={{ summary: {} }} projectId="project-a" />
      </MemoryRouter>,
    );
    expect(screen.getByText(/Legacy configuration.*revision 0/)).toBeInTheDocument();
    view.rerender(
      <MemoryRouter>
        <PolicyConfigurationProvenance
          evidence={{ policy_configuration: { revision: 9, raw: "private-value" } }}
          projectId="project-a"
        />
      </MemoryRouter>,
    );
    expect(screen.getByText(/unavailable or unsupported/)).toBeInTheDocument();
    expect(screen.queryByText(/Legacy configuration/)).not.toBeInTheDocument();
    expect(screen.queryByText(/private-value/)).not.toBeInTheDocument();
  });
});
