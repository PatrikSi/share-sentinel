import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AccessEvidencePanel } from "@/components/access-evidence-panel";
import { ApiError } from "@/lib/api";
import { markSessionAuthenticated, resetSession, type SessionUser } from "@/lib/auth";
import { IDENTITY_PROJECT, IDENTITY_RUN } from "@/test/identity-fixtures";

const { fetchMock } = vi.hoisted(() => ({ fetchMock: vi.fn() }));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiFetch: fetchMock,
}));
const user: SessionUser = {
  id: "reader",
  email: "synthetic@example.test",
  is_active: true,
  is_sysadmin: true,
  is_approved: true,
  approved_at: null,
  approved_by_user_id: null,
  ui_theme: "system",
};
function detail(label = "Private provider assessment", resourceId = 7) {
  return {
    resource: { id: resourceId, name: "Private provider resource" },
    overall: { assessment_state: "partial", outcome: "observed" },
    assessments: [
      {
        id: "assessment",
        kind: "direct_permissions",
        label,
        assessment_state: "partial",
        counts: { observed: 1, emitted: 1 },
        entries: [
          {
            id: 1,
            principal_display_name: "Private provider principal",
            normalized_rights: ["read"],
            inherited_state: "unknown",
          },
        ],
      },
    ],
    provenance: {
      pagination: { entries_truncated: true, next_entry_id: 1, assessments_truncated: false },
    },
  };
}
function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}
const props = {
  projectId: IDENTITY_PROJECT,
  runId: IDENTITY_RUN,
  resourceId: 7,
  resourceName: "Resource 7",
  onClose: vi.fn(),
};

describe("shared access-evidence admission boundary", () => {
  beforeEach(() => {
    resetSession();
    markSessionAuthenticated(user);
    fetchMock.mockReset();
  });
  it("withdraws provider and analysis siblings when a fresh identity read is denied, then explicitly rechecks", async () => {
    let restored = false;
    fetchMock.mockImplementation(async (path: string) => {
      if (path.includes("identity-snapshots")) throw new ApiError("Scope denied", 403);
      return detail(restored ? "Restored provider assessment" : undefined);
    });
    render(<AccessEvidencePanel {...props} />);
    await screen.findByRole("heading", { name: "Private provider assessment" });
    fireEvent.click(screen.getByRole("button", { name: "Load identity evidence" }));
    expect(await screen.findByText("Access evidence unavailable")).toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: "Private provider assessment" }),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Analyze stored evidence" })).not.toBeInTheDocument();
    restored = true;
    fireEvent.click(screen.getByRole("button", { name: "Retry access evidence" }));
    expect(
      await screen.findByRole("heading", { name: "Restored provider assessment" }),
    ).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.filter(([path]) => String(path).includes("identity-snapshots")),
    ).toHaveLength(1);
    expect(
      fetchMock.mock.calls.filter(([path]) => String(path).endsWith("/access-evidence")),
    ).toHaveLength(2);
  });
  it("withdraws provider and already-displayed analysis after a denied analysis continuation", async () => {
    fetchMock.mockImplementation(async (path: string) => {
      if (path.includes("effective-access?") && path.includes("cursor="))
        throw new ApiError("Scope denied", 403);
      if (path.includes("effective-access?"))
        return {
          analysis_state: "bounded",
          decision: "unknown",
          limitations: [],
          principals: {
            items: [
              {
                id: 9,
                display_name: "Private analyzed principal",
                resolution: "exact",
                effective_decision: "unknown",
              },
            ],
            next_cursor: "next",
          },
        };
      return detail();
    });
    render(<AccessEvidencePanel {...props} />);
    fireEvent.click(await screen.findByRole("button", { name: "Analyze stored evidence" }));
    await screen.findByText("Private analyzed principal");
    fireEvent.click(screen.getByRole("button", { name: "Load more principals" }));
    expect(await screen.findByText("Access evidence unavailable")).toBeInTheDocument();
    expect(screen.queryByText("Private analyzed principal")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("heading", { name: "Private provider assessment" }),
    ).not.toBeInTheDocument();
  });
  it.each(["success", "denial"] as const)(
    "rejects an old resource's late %s after changing scope",
    async (outcome) => {
      const old = deferred<ReturnType<typeof detail>>();
      fetchMock.mockImplementation((path: string) => {
        if (path.includes("/resources/7/access-evidence?")) return old.promise;
        return Promise.resolve(
          path.includes("/resources/8/") ? detail("Current resource assessment", 8) : detail(),
        );
      });
      const view = render(<AccessEvidencePanel {...props} />);
      fireEvent.click(await screen.findByRole("button", { name: "Load more permission entries" }));
      const signal = fetchMock.mock.calls.at(-1)![1].signal as AbortSignal;
      view.rerender(<AccessEvidencePanel {...props} resourceId={8} resourceName="Resource 8" />);
      expect(
        screen.queryByRole("heading", { name: "Private provider assessment" }),
      ).not.toBeInTheDocument();
      await screen.findByRole("heading", { name: "Current resource assessment" });
      expect(signal.aborted).toBe(true);
      await act(async () => {
        if (outcome === "success") old.resolve(detail("Obsolete resource assessment"));
        else old.reject(new ApiError("Old scope missing", 404));
      });
      await waitFor(() =>
        expect(screen.getByRole("heading", { name: "Current resource assessment" })).toBeInTheDocument(),
      );
      expect(screen.queryByText("Access evidence unavailable")).not.toBeInTheDocument();
      expect(
        screen.queryByRole("heading", { name: "Obsolete resource assessment" }),
      ).not.toBeInTheDocument();
    },
  );
  it("withdraws old details during same-user security-profile revalidation", async () => {
    const pending = deferred<ReturnType<typeof detail>>();
    fetchMock.mockResolvedValueOnce(detail()).mockReturnValueOnce(pending.promise);
    render(<AccessEvidencePanel {...props} />);
    await screen.findByRole("heading", { name: "Private provider assessment" });
    act(() => markSessionAuthenticated({ ...user, is_sysadmin: false }));
    expect(
      screen.queryByRole("heading", { name: "Private provider assessment" }),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Load identity evidence" })).not.toBeInTheDocument();
    await act(async () => {
      pending.resolve(detail("Revalidated provider assessment"));
    });
    expect(
      await screen.findByRole("heading", { name: "Revalidated provider assessment" }),
    ).toBeInTheDocument();
  });
});
