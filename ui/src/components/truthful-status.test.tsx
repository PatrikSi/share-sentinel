import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { EvidenceValue } from "@/components/evidence-value";
import { HonestProgress } from "@/components/honest-progress";
import { QueryStateNotice } from "@/components/query-state-notice";

describe("truthful evidence presentation", () => {
  it("renders unavailable evidence distinctly from a confirmed zero", () => {
    const { rerender } = render(<div data-testid="value"><EvidenceValue status="unavailable" value={0} /></div>);
    expect(screen.getByTestId("value")).toHaveTextContent("Unavailable");
    expect(screen.getByTestId("value")).not.toHaveTextContent(/^0$/);

    rerender(<div data-testid="value"><EvidenceValue status="ready" value={0} /></div>);
    expect(screen.getByTestId("value")).toHaveTextContent(/^0$/);

    rerender(<div data-testid="value"><EvidenceValue status="loading" value={42} /></div>);
    expect(screen.getByLabelText("Loading evidence")).toBeInTheDocument();
    expect(screen.getByTestId("value")).not.toHaveTextContent("42");

    rerender(<div data-testid="value"><EvidenceValue status="refreshing" value={42} /></div>);
    expect(screen.getByTestId("value")).toHaveTextContent(/^42$/);

    rerender(<div data-testid="value"><EvidenceValue status="stale" value={42} /></div>);
    expect(screen.getByTestId("value")).toHaveTextContent(/^42$/);
  });

  it("uses a determinate progressbar only for a measured value", () => {
    const { rerender } = render(
      <HonestProgress label="Artifact upload" state="active" toneClassName="bg-sky-500" value={37} />,
    );
    expect(screen.getByRole("progressbar", { name: "Artifact upload" })).toHaveAttribute("aria-valuenow", "37");

    rerender(<HonestProgress label="Worker ingest" state="active" toneClassName="bg-sky-500" />);
    const indeterminate = screen.getByRole("progressbar", { name: "Worker ingest" });
    expect(indeterminate).not.toHaveAttribute("aria-valuenow");
    expect(indeterminate).toHaveAttribute("aria-valuetext", "In progress; completion percentage unavailable");
  });

  it("gives terminal state precedence over a conflicting measured value", () => {
    const { rerender } = render(
      <HonestProgress label="Artifact upload" state="failed" toneClassName="bg-rose-500" value={37} />,
    );
    const failed = screen.getByRole("progressbar", { name: "Artifact upload" });
    expect(failed).toHaveAttribute("aria-valuenow", "37");
    expect(failed).toHaveAttribute("aria-valuetext", "Failed at 37%");

    rerender(<HonestProgress label="Artifact upload" state="complete" toneClassName="bg-emerald-500" value={37} />);
    const complete = screen.getByRole("progressbar", { name: "Artifact upload" });
    expect(complete).toHaveAttribute("aria-valuenow", "100");
    expect(complete).toHaveAttribute("aria-valuetext", "Complete");
  });

  it("explains retained stale data and exposes recovery", () => {
    const retry = vi.fn();
    render(
      <QueryStateNotice
        label="audit events"
        state={{ status: "stale", error: "request timed out", lastConfirmedAt: "2026-08-31T12:00:00Z" }}
        onRetry={retry}
      />,
    );

    expect(screen.getByRole("alert")).toHaveTextContent("Showing data last confirmed");
    expect(screen.getByRole("alert")).toHaveTextContent("request timed out");
    fireEvent.click(screen.getByRole("button", { name: "Retry audit events" }));
    expect(retry).toHaveBeenCalledOnce();
  });
});
