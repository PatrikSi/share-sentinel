import { act, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { RunActivityPanel } from "@/components/run-activity-panel";

const { apiFetchMock } = vi.hoisted(() => ({ apiFetchMock: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiFetch: apiFetchMock }));
const event = { id: 1, ts: "2026-12-20T12:00:00Z", action: "INGEST_COMPLETED", metadata: { counts: { errors: 65_536 } } };
const props = { projectId: "project-a", runId: "run-a", status: undefined as string | undefined, errorCount: undefined as number | undefined, reloadNonce: 0, formatBytes: (value: number) => `${value} B` };
function deferred<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>((done) => { resolve = done; }); return { promise, resolve }; }

describe("run activity ownership", () => {
  beforeEach(() => apiFetchMock.mockReset());

  it("waits for metadata and makes one initial admitted request", async () => {
    apiFetchMock.mockResolvedValue({ items: [event] });
    const view = render(<RunActivityPanel {...props} />);
    expect(apiFetchMock).not.toHaveBeenCalled();
    view.rerender(<RunActivityPanel {...props} status="COMPLETE" errorCount={65_536} />);
    expect(await screen.findByText(/65,536 diagnostic records/)).toBeInTheDocument();
    view.rerender(<RunActivityPanel {...props} status="COMPLETE" errorCount={65_536} />);
    expect(apiFetchMock).toHaveBeenCalledTimes(1);
  });

  it("keeps same-run activity visible during refresh but immediately hides it across runs", async () => {
    const refresh = deferred<unknown>();
    const next = deferred<unknown>();
    apiFetchMock.mockResolvedValueOnce({ items: [event] }).mockReturnValueOnce(refresh.promise).mockReturnValueOnce(next.promise);
    const view = render(<RunActivityPanel {...props} status="COMPLETE" />);
    await screen.findByText(/65,536 diagnostic records/);
    view.rerender(<RunActivityPanel {...props} status="COMPLETE" reloadNonce={1} />);
    expect(screen.getByText(/65,536 diagnostic records/)).toBeInTheDocument();
    view.rerender(<RunActivityPanel {...props} status="COMPLETE" projectId="project-b" runId="run-b" reloadNonce={1} />);
    expect(screen.queryByText(/65,536 diagnostic records/)).not.toBeInTheDocument();
    expect(apiFetchMock.mock.calls[1][1].signal.aborted).toBe(true);
    await act(async () => refresh.resolve({ items: [event] }));
    expect(screen.queryByText(/65,536 diagnostic records/)).not.toBeInTheDocument();
    await act(async () => next.resolve({ items: [] }));
    await waitFor(() => expect(screen.getByText("No run activity is available yet.")).toBeInTheDocument());
  });
});
