import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { EvidenceReportDownload } from "@/components/evidence-report-download";

const { blobMock } = vi.hoisted(() => ({ blobMock: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiFetchBlob: blobMock }));
const path = "/projects/p/comparisons/c/report";
const valid = { blob: new Blob(["report"]), filename: "evidence.html", contentType: "text/html; charset=utf-8", reportId: "report-1", reportSchemaVersion: "1", reportTruncated: true };

describe("Evidence report download", () => {
  beforeEach(() => {
    blobMock.mockReset();
    vi.stubGlobal("URL", class extends URL { static createObjectURL = vi.fn(() => "blob:report"); static revokeObjectURL = vi.fn(); });
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined);
  });
  afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals(); });

  it("downloads recognized reports and explicitly identifies bounded excerpts", async () => {
    blobMock.mockResolvedValue(valid);
    render(<EvidenceReportDownload kind="comparison" path={path} />);
    fireEvent.click(screen.getByRole("button", { name: "Download HTML (printable)" }));
    expect(await screen.findByText("Partial report download started")).toBeInTheDocument();
    expect(blobMock).toHaveBeenCalledWith(`${path}?format=html`, expect.objectContaining({ signal: expect.any(AbortSignal) }));
    expect(screen.getByText(/Each download captures a new snapshot/)).toBeInTheDocument();
    expect(screen.getByText(/report-1/)).toBeInTheDocument();
  });

  it.each(["failure", "unrecognized"])("keeps %s responses from becoming evidence downloads", async (mode) => {
    if (mode === "failure") blobMock.mockRejectedValue(new Error("Report permission denied"));
    else blobMock.mockResolvedValue({ ...valid, reportId: null });
    render(<EvidenceReportDownload kind="finding" path="/finding/report" />);
    fireEvent.click(screen.getByRole("button", { name: "Download JSON" }));
    expect(await screen.findByText("Evidence report unavailable")).toBeInTheDocument();
    expect(URL.createObjectURL).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Download JSON" })).toBeEnabled();
  });

  it("cancels a previous target and ignores its late result after the finding changes", async () => {
    let resolve!: (value: typeof valid) => void;
    blobMock.mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
    const view = render(<EvidenceReportDownload kind="finding" path="/first/report" />);
    fireEvent.click(screen.getByRole("button", { name: "Download HTML (printable)" }));
    const oldSignal = blobMock.mock.calls[0][1].signal as AbortSignal;
    view.rerender(<EvidenceReportDownload kind="finding" path="/second/report" />);
    await waitFor(() => expect(screen.getByRole("button", { name: "Download JSON" })).toBeEnabled());
    expect(oldSignal.aborted).toBe(true);
    await act(async () => resolve(valid));
    expect(URL.createObjectURL).not.toHaveBeenCalled();
    expect(screen.queryByText("Partial report download started")).not.toBeInTheDocument();
  });
});
