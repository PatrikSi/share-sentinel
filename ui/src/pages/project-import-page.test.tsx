import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ProjectImportPage } from "@/pages/project-import-page";
import { ApiError } from "@/lib/api";

const { apiFetchMock, uploadMock } = vi.hoisted(() => ({ apiFetchMock: vi.fn(), uploadMock: vi.fn() }));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiFetch: apiFetchMock,
  apiUploadArtifact: uploadMock,
}));

const base = "/projects/project-1";

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function scanFile(name: string, contents = "{\"schema_version\":1}") {
  return new File([contents], name, { type: "application/json" });
}

function runRecord(id: string, status = "PENDING_UPLOAD") {
  return {
    id, project_id: "project-1", name: "Recorded scan", description: null, status,
    created_at: "2026-10-13T10:00:00Z", artifact_size: status === "PENDING_UPLOAD" ? null : 128,
    artifact_sha256: null, artifact_content_type: null, ingest_progress: {}, summary: {},
    collection_context: {}, target_scope: {},
  };
}

function mockApi(options: {
  role?: string;
  roleRead?: () => Promise<unknown>;
  readRun?: (id: string) => Promise<unknown>;
} = {}) {
  apiFetchMock.mockImplementation(async (path: string, init?: RequestInit) => {
    if (path === base) return { id: "project-1", name: "Project One" };
    if (path === `${base}/my-role`) return options.roleRead ? options.roleRead() : { role: options.role || "operator" };
    if (path === `${base}/runs` && init?.method === "POST") {
      const payload = JSON.parse(String(init.body));
      return { ...runRecord(payload.run_id), name: payload.name, description: payload.description };
    }
    if (path.startsWith(`${base}/runs/`) && (!init?.method || init.method === "GET")) {
      const id = path.slice(`${base}/runs/`.length);
      return options.readRun ? options.readRun(id) : runRecord(id);
    }
    throw new Error(`Unexpected request: ${path}`);
  });
}

function show() {
  return render(<MemoryRouter initialEntries={[`${base}/import`]}><Routes>
    <Route path="/projects/:projectId/import" element={<ProjectImportPage />} />
    <Route path="/projects/:projectId/runs/:runId" element={<p>Opened run details</p>} />
  </Routes></MemoryRouter>);
}

function filePicker() {
  return screen.getByLabelText("Scan files") as HTMLInputElement;
}

async function readyPicker() {
  const input = filePicker();
  await waitFor(() => expect(input).toBeEnabled());
  return input;
}

function selectFiles(files: File[]) {
  fireEvent.change(filePicker(), { target: { files } });
}

function dropFiles(files: File[]) {
  const dropZone = filePicker().closest("label");
  expect(dropZone).not.toBeNull();
  fireEvent.drop(dropZone as HTMLElement, { dataTransfer: { files } });
}

async function fileRow(name: string) {
  const filename = await screen.findByText(name, { exact: true });
  const row = filename.closest("li, article, tr");
  expect(row).not.toBeNull();
  return within(row as HTMLElement);
}

function createdRuns() {
  return apiFetchMock.mock.calls
    .filter(([path, init]) => path === `${base}/runs` && init?.method === "POST")
    .map(([, init]) => JSON.parse(String(init.body)) as { run_id: string; name: string; description: string | null });
}

function uploadedRunId(index = 0) {
  return String(uploadMock.mock.calls[index][0]).split("/").at(-2) as string;
}

describe("Batch scan import", () => {
  beforeEach(() => {
    apiFetchMock.mockReset();
    uploadMock.mockReset();
    mockApi();
    uploadMock.mockResolvedValue({ ok: true, queued: true });
  });

  it("automatically imports selected files as separately named runs and keeps their run links on the import page", async () => {
    show();
    const picker = await readyPicker();
    expect(picker).toHaveAttribute("multiple");
    fireEvent.click(screen.getByText("Optional run details"));
    fireEvent.change(screen.getByLabelText("Description"), { target: { value: "  Finance collector evidence  " } });
    const files = [scanFile("finance.first.ndjson.gz"), scanFile("Finance second.JSON")];
    selectFiles(files);

    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(2));
    const runs = createdRuns();
    expect(runs.map((run) => run.name)).toEqual(files.map((file) => file.name));
    expect(runs.map((run) => run.description)).toEqual(["Finance collector evidence", "Finance collector evidence"]);
    expect(new Set(runs.map((run) => run.run_id)).size).toBe(2);
    expect(uploadMock.mock.calls.map(([, file]) => file)).toEqual(files);
    expect(uploadMock.mock.calls.every(([, , options]) => options.createOnly === true)).toBe(true);
    for (const run of runs) {
      expect((await fileRow(run.name)).getByRole("link", { name: "View run" })).toHaveAttribute("href", `${base}/runs/${run.run_id}`);
    }
    expect(screen.queryByText("Opened run details")).not.toBeInTheDocument();
    expect(filePicker()).toBeInTheDocument();
  });

  it("automatically imports every dropped valid artifact", async () => {
    show();
    await readyPicker();
    const files = [scanFile("east.jsonl"), scanFile("west.json.gz")];
    dropFiles(files);

    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(2));
    expect(createdRuns().map((run) => run.name)).toEqual(["east.jsonl", "west.json.gz"]);
    expect(uploadMock.mock.calls.map(([, file]) => file)).toEqual(files);
    expect(screen.queryByText("Opened run details")).not.toBeInTheDocument();
  });

  it("uploads one file at a time and appends new selections to the active queue", async () => {
    const first = deferred<unknown>();
    const second = deferred<unknown>();
    const third = deferred<unknown>();
    uploadMock.mockImplementationOnce(() => first.promise).mockImplementationOnce(() => second.promise).mockImplementationOnce(() => third.promise);
    show();
    await readyPicker();
    const files = [scanFile("one.ndjson"), scanFile("two.ndjson"), scanFile("three.ndjson")];
    selectFiles(files.slice(0, 2));
    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(1));
    expect(createdRuns()).toHaveLength(1);
    expect(filePicker()).toBeEnabled();
    selectFiles([files[2]]);
    await fileRow(files[2].name);
    expect(uploadMock).toHaveBeenCalledTimes(1);

    await act(async () => first.resolve({ ok: true, queued: true }));
    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(2));
    expect(createdRuns()).toHaveLength(2);
    const accepted = await fileRow(files[0].name);
    expect(accepted.getByRole("link", { name: "View run" })).toHaveAttribute("target", "_blank");
    expect(accepted.getByRole("link", { name: "View run" })).toHaveAttribute("rel", "noopener noreferrer");
    await act(async () => second.resolve({ ok: true, queued: true }));
    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(3));
    await act(async () => third.resolve({ ok: true, queued: true }));
    expect(createdRuns().map((run) => run.name)).toEqual(files.map((file) => file.name));
    expect(accepted.getByRole("link", { name: "View run" })).not.toHaveAttribute("target");
  });

  it.each([1, 2])("uses a custom run name only when selecting a single file (%s selected)", async (count) => {
    show();
    await readyPicker();
    fireEvent.click(screen.getByText("Optional run details"));
    fireEvent.change(screen.getByLabelText("Run name (single file, optional)"), { target: { value: "  Quarterly finance review  " } });
    const files = [scanFile("first.ndjson"), scanFile("second.ndjson")].slice(0, count);
    selectFiles(files);

    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(count));
    expect(createdRuns().map((run) => run.name)).toEqual(count === 1 ? ["Quarterly finance review"] : files.map((file) => file.name));
    if (count === 1) expect((await fileRow(files[0].name)).getByText(/Run: Quarterly finance review/)).toBeInTheDocument();
  });

  it("ignores repeat drops of the same file object while its upload is active", async () => {
    const transfer = deferred<unknown>();
    uploadMock.mockImplementationOnce(() => transfer.promise);
    show();
    await readyPicker();
    const original = scanFile("same-scan.ndjson");
    selectFiles([original]);
    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(1));
    dropFiles([original, original]);
    expect(screen.getAllByRole("article", { name: original.name })).toHaveLength(1);
    expect(screen.getByText(/already in the upload list/)).toBeInTheDocument();
    expect(createdRuns()).toHaveLength(1);

    await act(async () => transfer.resolve({ ok: true, queued: true }));
    await (await fileRow(original.name)).findByText("Uploaded");
    expect(screen.getAllByRole("article", { name: original.name })).toHaveLength(1);
    expect(createdRuns()).toHaveLength(1);
    expect(uploadMock).toHaveBeenCalledTimes(1);
  });

  it("imports distinct file objects separately even when their names, sizes, and modification dates match", async () => {
    const transfer = deferred<unknown>();
    uploadMock.mockImplementationOnce(() => transfer.promise);
    show();
    await readyPicker();
    const original = scanFile("matching-metadata.ndjson");
    const separate = new File(["{\"schema_version\":1}"], original.name, { type: original.type, lastModified: original.lastModified });
    expect(separate.size).toBe(original.size);
    selectFiles([original]);
    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(1));
    dropFiles([separate]);
    expect(screen.getAllByRole("article", { name: original.name })).toHaveLength(2);
    expect(uploadMock).toHaveBeenCalledTimes(1);
    await act(async () => transfer.resolve({ ok: true, queued: true }));

    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(2));
    const runs = createdRuns();
    expect(runs.map((run) => run.name)).toEqual([original.name, separate.name]);
    expect(runs[0].run_id).not.toBe(runs[1].run_id);
    expect(uploadMock.mock.calls[0][1]).toBe(original);
    expect(uploadMock.mock.calls[1][1]).toBe(separate);
  });

  it("shows invalid files individually while continuing to upload the valid files", async () => {
    show();
    await readyPicker();
    const tooLong = `${"x".repeat(251)}.json`;
    selectFiles([scanFile("zero.ndjson", ""), scanFile("archive.gz"), scanFile(tooLong), scanFile("good.jsonl.gz")]);

    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(1));
    expect((await fileRow("zero.ndjson")).getByText(/empty/i)).toBeInTheDocument();
    expect((await fileRow("archive.gz")).getByText(/unsupported|supported.*suffix|ambiguous/i)).toBeInTheDocument();
    expect((await fileRow(tooLong)).getByText(/255|too long/i)).toBeInTheDocument();
    expect(createdRuns().map((run) => run.name)).toEqual(["good.jsonl.gz"]);
    expect((await fileRow("good.jsonl.gz")).getByRole("link", { name: "View run" })).toBeInTheDocument();
  });

  it("reports an accepted upload awaiting enqueue recovery without claiming that ingest completed", async () => {
    uploadMock.mockResolvedValue({ ok: true, queued: false });
    show();
    await readyPicker();
    selectFiles([scanFile("waiting.ndjson")]);

    const row = await fileRow("waiting.ndjson");
    expect(await row.findByText("Waiting for worker")).toBeInTheDocument();
    expect(row.queryByText(/^Complete$/i)).not.toBeInTheDocument();
    expect(row.queryByRole("button", { name: /Retry upload/i })).not.toBeInTheDocument();
    expect(row.getByRole("link", { name: "View run" })).toBeInTheDocument();
    expect(screen.queryByText("Opened run details")).not.toBeInTheDocument();
  });

  it("preserves a failed file for retry and continues with the next file", async () => {
    uploadMock.mockRejectedValueOnce(new Error("Collector delivery interrupted")).mockResolvedValueOnce({ ok: true, queued: true });
    show();
    await readyPicker();
    selectFiles([scanFile("interrupted.ndjson"), scanFile("next.ndjson")]);

    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(2));
    const failed = await fileRow("interrupted.ndjson");
    expect(failed.getByText(/Collector delivery interrupted/)).toBeInTheDocument();
    expect(failed.getByRole("button", { name: /Retry upload/i })).toBeEnabled();
    expect((await fileRow("next.ndjson")).getByRole("link", { name: "View run" })).toBeInTheDocument();
  });

  it("blocks file selection and drop until the project role is confirmed", async () => {
    const permission = deferred<unknown>();
    mockApi({ roleRead: () => permission.promise });
    show();
    expect(filePicker()).toBeDisabled();
    dropFiles([scanFile("early.ndjson")]);
    selectFiles([scanFile("early.json")]);
    expect(uploadMock).not.toHaveBeenCalled();
    expect(createdRuns()).toHaveLength(0);
    await act(async () => permission.resolve({ role: "operator" }));
    await readyPicker();
    expect(uploadMock).not.toHaveBeenCalled();
    expect(createdRuns()).toHaveLength(0);
  });

  it.each(["viewer", "unavailable"])("blocks uploads when project access is %s", async (access) => {
    mockApi(access === "viewer" ? { role: "viewer" } : { roleRead: async () => { throw new Error("Role service unavailable"); } });
    show();
    await screen.findByText(access === "viewer" ? /operator.*administrator|operator.*admin/i : /Role service unavailable/);
    expect(filePicker()).toBeDisabled();
    dropFiles([scanFile("blocked.ndjson")]);
    selectFiles([scanFile("blocked.json")]);
    expect(uploadMock).not.toHaveBeenCalled();
    expect(createdRuns()).toHaveLength(0);
  });

  it("cancels a transfer and verifies the same run before retrying its upload", async () => {
    const transfer = deferred<unknown>();
    const inspected = deferred<unknown>();
    mockApi({ readRun: () => inspected.promise });
    uploadMock.mockImplementationOnce((_path: string, _file: File, options: { signal: AbortSignal }) => {
      options.signal.addEventListener("abort", () => transfer.reject(new DOMException("Upload cancelled", "AbortError")), { once: true });
      return transfer.promise;
    }).mockResolvedValueOnce({ ok: true, queued: true });
    show();
    await readyPicker();
    selectFiles([scanFile("cancelled.ndjson")]);
    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(1));
    const runId = uploadedRunId();
    const row = await fileRow("cancelled.ndjson");
    fireEvent.click(row.getByRole("button", { name: /Cancel upload/i }));
    await waitFor(() => expect(row.getByRole("button", { name: /Retry upload/i })).toBeEnabled());
    expect(uploadMock.mock.calls[0][2].signal.aborted).toBe(true);
    fireEvent.click(row.getByRole("button", { name: /Retry upload/i }));

    await waitFor(() => expect(apiFetchMock).toHaveBeenCalledWith(`${base}/runs/${runId}`, expect.anything()));
    expect(uploadMock).toHaveBeenCalledTimes(1);
    await act(async () => inspected.resolve(runRecord(runId)));
    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(2));
    expect(uploadedRunId(1)).toBe(runId);
    expect(createdRuns()).toHaveLength(1);
    expect(row.getByRole("link", { name: "View run" })).toHaveAttribute("href", `${base}/runs/${runId}`);
  });

  it("keeps an aborted transfer cancelled when its transport resolves late and then continues the queue", async () => {
    const cancelled = deferred<unknown>();
    const next = deferred<unknown>();
    uploadMock.mockImplementationOnce(() => cancelled.promise).mockImplementationOnce(() => next.promise);
    show();
    await readyPicker();
    selectFiles([scanFile("cancelled-late.ndjson"), scanFile("after-cancel.ndjson")]);
    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(1));
    const row = await fileRow("cancelled-late.ndjson");
    fireEvent.click(row.getByRole("button", { name: "Cancel upload" }));
    expect(uploadMock.mock.calls[0][2].signal.aborted).toBe(true);
    await act(async () => cancelled.resolve({ ok: true, queued: true }));

    expect(await row.findByText("Cancelled")).toBeInTheDocument();
    expect(row.queryByText("Uploaded")).not.toBeInTheDocument();
    expect(row.getByRole("button", { name: "Retry upload" })).toBeEnabled();
    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(2));
    expect(createdRuns().map((run) => run.name)).toEqual(["cancelled-late.ndjson", "after-cancel.ndjson"]);
    await act(async () => next.resolve({ ok: true, queued: true }));
    expect(await (await fileRow("after-cancel.ndjson")).findByText("Uploaded")).toBeInTheDocument();
  });

  it("aborts an upload on unmount and ignores its late completion without starting the remaining queue", async () => {
    const transfer = deferred<unknown>();
    uploadMock.mockImplementationOnce(() => transfer.promise);
    const view = show();
    await readyPicker();
    selectFiles([scanFile("leaving.ndjson"), scanFile("must-stay-queued.ndjson")]);
    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(1));
    const signal = uploadMock.mock.calls[0][2].signal as AbortSignal;
    expect(signal.aborted).toBe(false);
    view.unmount();
    expect(signal.aborted).toBe(true);
    await act(async () => transfer.resolve({ ok: true, queued: true }));

    expect(uploadMock).toHaveBeenCalledTimes(1);
    expect(createdRuns().map((run) => run.name)).toEqual(["leaving.ndjson"]);
    expect(screen.queryByText("must-stay-queued.ndjson")).not.toBeInTheDocument();
    expect(screen.queryByText("Opened run details")).not.toBeInTheDocument();
  });

  it.each(["UPLOADED", "INGESTING", "COMPLETE", "FAILED"])("recognizes a %s run with a stored artifact after ambiguous upload failure without creating or uploading again", async (status) => {
    const inspected = deferred<unknown>();
    mockApi({ readRun: () => inspected.promise });
    uploadMock.mockRejectedValueOnce(new Error("Connection lost; delivery status unknown"));
    show();
    await readyPicker();
    selectFiles([scanFile("accepted.ndjson")]);
    const row = await fileRow("accepted.ndjson");
    const retry = await row.findByRole("button", { name: /Retry upload/i });
    const runId = uploadedRunId();
    fireEvent.click(retry);
    await waitFor(() => expect(apiFetchMock).toHaveBeenCalledWith(`${base}/runs/${runId}`, expect.anything()));
    await act(async () => inspected.resolve(runRecord(runId, status)));

    await waitFor(() => expect(row.queryByRole("button", { name: /Retry upload/i })).not.toBeInTheDocument());
    expect(uploadMock).toHaveBeenCalledTimes(1);
    expect(createdRuns()).toHaveLength(1);
    expect(row.getByRole("link", { name: "View run" })).toHaveAttribute("href", `${base}/runs/${runId}`);
    expect(row.getByText("Already uploaded")).toBeInTheDocument();
  });

  it("keeps retry blocked when the existing run cannot be authoritatively read", async () => {
    mockApi({ readRun: async () => { throw new ApiError("Run service unavailable", 503); } });
    uploadMock.mockRejectedValueOnce(new Error("Connection lost; delivery status unknown"));
    show();
    await readyPicker();
    selectFiles([scanFile("unavailable.ndjson")]);
    const row = await fileRow("unavailable.ndjson");
    fireEvent.click(await row.findByRole("button", { name: /Retry upload/i }));

    expect(await row.findByText(/Run service unavailable/)).toBeInTheDocument();
    expect(uploadMock).toHaveBeenCalledTimes(1);
    expect(createdRuns()).toHaveLength(1);
    expect(row.getByRole("button", { name: /Retry upload/i })).toBeEnabled();
  });

  it("recreates only the same requested UUID after a retry confirms that the run was not created", async () => {
    mockApi({ readRun: async () => { throw new ApiError("Run not found", 404); } });
    let requestedRunId = "";
    const normalApi = apiFetchMock.getMockImplementation()!;
    apiFetchMock.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path === `${base}/runs` && init?.method === "POST" && !requestedRunId) {
        requestedRunId = JSON.parse(String(init.body)).run_id;
        throw new Error("Create request timed out; delivery status unknown");
      }
      return normalApi(path, init);
    });
    show();
    await readyPicker();
    selectFiles([scanFile("create-retry.ndjson")]);
    const row = await fileRow("create-retry.ndjson");
    fireEvent.click(await row.findByRole("button", { name: /Retry upload/i }));

    await waitFor(() => expect(uploadMock).toHaveBeenCalledTimes(1));
    expect(createdRuns().map((run) => run.run_id)).toEqual([requestedRunId, requestedRunId]);
    expect(uploadedRunId()).toBe(requestedRunId);
    expect(row.getByRole("link", { name: "View run" })).toHaveAttribute("href", `${base}/runs/${requestedRunId}`);
  });
});
