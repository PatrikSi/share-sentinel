import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SourcePicker } from "@/components/source-picker";

const { apiFetchMock } = vi.hoisted(() => ({ apiFetchMock: vi.fn() }));
vi.mock("@/lib/api", () => ({ apiFetch: apiFetchMock }));
const sourceId = "00000000-0000-4000-8000-000000000001";
const source = { id: sourceId, display_name: "Finance shares", provider: "smb" };

describe("Source picker", () => {
  beforeEach(() => { apiFetchMock.mockReset(); });

  it("retains a selected source while a bounded server search is pending or fails", async () => {
    apiFetchMock.mockImplementation(async (path: string) => {
      if (path.endsWith(sourceId)) return source;
      const url = new URL(path, "http://localhost");
      expect(url.searchParams.get("limit")).toBe("50");
      if (url.searchParams.has("q")) throw new Error("Search temporarily unavailable");
      return { items: [source], next_cursor: "another-page" };
    });
    const onChange = vi.fn();
    render(<SourcePicker onChange={onChange} projectId="project-1" value={sourceId} />);
    expect(await screen.findByRole("option", { name: "Finance shares · smb" })).toBeInTheDocument();
    expect(screen.getByText(/Showing the first 50 matches/)).toBeInTheDocument();
    fireEvent.change(screen.getByRole("searchbox", { name: "Find source" }), { target: { value: "missing" } });
    expect(screen.getByRole("combobox", { name: "Source" })).toHaveValue(sourceId);
    expect(await screen.findByRole("alert")).toHaveTextContent("Search temporarily unavailable");
    expect(screen.getByRole("combobox", { name: "Source" })).toHaveValue(sourceId);
    expect(onChange).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Retry source search" }));
    await waitFor(() => expect(apiFetchMock.mock.calls.filter(([path]) => String(path).includes("q=missing"))).toHaveLength(2));
  });

  it("ignores a late result from an abandoned search", async () => {
    let resolveOld!: (value: unknown) => void;
    apiFetchMock.mockImplementation((path: string) => {
      const url = new URL(path, "http://localhost");
      const query = url.searchParams.get("q");
      if (query === "old") return new Promise((resolve) => { resolveOld = resolve; });
      if (query === "new") return Promise.resolve({ items: [source] });
      return Promise.resolve({ items: [] });
    });
    render(<SourcePicker onChange={vi.fn()} projectId="project-1" value="" />);
    const input = screen.getByRole("searchbox", { name: "Find source" });
    fireEvent.change(input, { target: { value: "old" } });
    await waitFor(() => expect(resolveOld).toBeDefined());
    fireEvent.change(input, { target: { value: "new" } });
    expect(await screen.findByRole("option", { name: "Finance shares · smb" })).toBeInTheDocument();
    resolveOld({ items: [{ ...source, display_name: "Stale name" }] });
    await waitFor(() => expect(screen.queryByRole("option", { name: /Stale name/ })).not.toBeInTheDocument());
    expect(screen.getByRole("option", { name: "Finance shares · smb" })).toBeInTheDocument();
  });
});
