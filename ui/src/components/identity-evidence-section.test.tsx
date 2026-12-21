import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api";
import { markSessionAuthenticated, resetSession, type SessionUser } from "@/lib/auth";
import { IdentityEvidenceSection } from "@/components/identity-evidence-section";
import { IdentityEvidenceDisclosure } from "@/components/identity-evidence-disclosure";
import {
  edgePageFixture,
  IDENTITY_GROUP,
  IDENTITY_PROJECT,
  IDENTITY_RUN,
  IDENTITY_SNAPSHOT,
  IDENTITY_SUBJECT,
  identityExplanationFixture,
  identitySubject,
  membershipPathsFixture,
  nodePageFixture,
  snapshotListFixture,
} from "@/test/identity-fixtures";

const { fetchMock } = vi.hoisted(() => ({ fetchMock: vi.fn() }));
vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/api")>()),
  apiFetch: fetchMock,
}));
const user: SessionUser = {
  id: "reader",
  email: "synthetic@example.test",
  is_active: true,
  is_sysadmin: false,
  is_approved: true,
  approved_at: null,
  approved_by_user_id: null,
  ui_theme: "system",
};
const props = {
  projectId: IDENTITY_PROJECT,
  runId: IDENTITY_RUN,
  resourceId: 7,
  onAccessDenied: vi.fn(),
};
function routed(path: string) {
  const url = new URL(path, "http://fixture"),
    pathname = url.pathname;
  if (pathname.endsWith("/identity-snapshots")) return snapshotListFixture();
  if (pathname.endsWith("/nodes")) return nodePageFixture(url.searchParams.get("kind") || "all");
  if (pathname.endsWith("/edges")) return edgePageFixture();
  if (pathname.endsWith("/membership-paths")) return membershipPathsFixture();
  if (pathname.endsWith("/identity-explanation")) return identityExplanationFixture();
  throw Error("Unexpected synthetic identity read");
}
async function chooseSubject() {
  fireEvent.change(await screen.findByLabelText("Identity snapshot (stable ID)"), {
    target: { value: IDENTITY_SNAPSHOT },
  });
  fireEvent.change(await screen.findByLabelText("Subject identity (stable IDs first)"), {
    target: { value: IDENTITY_SUBJECT },
  });
  expect(await screen.findByRole("heading", { name: "Selected subject" })).toBeInTheDocument();
}
describe("identity evidence analyst workflow", () => {
  beforeEach(() => {
    resetSession();
    markSessionAuthenticated(user);
    props.onAccessDenied.mockReset();
    fetchMock.mockReset();
    fetchMock.mockImplementation(async (path: string) => routed(path));
  });
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });
  it("keeps code/data loading explicit, then remounts with a fresh audited read after collapse", async () => {
    render(<IdentityEvidenceDisclosure {...props} />);
    expect(fetchMock).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Load identity evidence" }));
    await screen.findByLabelText("Identity snapshot (stable ID)");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Hide identity details" }));
    expect(screen.queryByLabelText("Identity snapshot (stable ID)")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Load identity evidence" }));
    await screen.findByLabelText("Identity snapshot (stable ID)");
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
  it("selects stable IDs, shows source/issuer/expiry and matches direct records without an effective allow", async () => {
    render(<IdentityEvidenceSection {...props} />);
    await chooseSubject();
    expect(screen.getByText(identitySubject.native_id, { exact: true })).toBeInTheDocument();
    expect(screen.getByText("Display label: Synthetic subject")).toBeInTheDocument();
    expect(screen.getByText("Issuer scope")).toBeInTheDocument();
    expect(screen.getByText("Expires at")).toBeInTheDocument();
    expect(screen.getByText("Identity coverage is incomplete")).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([path]) => String(path).includes("identity-explanation"))).toBe(
      false,
    );
    fireEvent.click(screen.getByRole("button", { name: "Explain selected subject" }));
    const table = await screen.findByRole("table", {
      name: "Historical direct entries; no effective-access decision",
    });
    expect(within(table).getByText("Allow", { exact: true })).toBeInTheDocument();
    expect(
      screen.getByText("Identity evidence does not calculate effective access"),
    ).toBeInTheDocument();
    expect(screen.queryByText(/^Effective decision: Allow$/)).not.toBeInTheDocument();
    expect(
      fetchMock.mock.calls.find(([path]) => String(path).includes("identity-explanation"))![0],
    ).toContain(`subject_key=${IDENTITY_SUBJECT}`);
    expect(
      fetchMock.mock.calls.find(([path]) => String(path).includes("identity-explanation"))![0],
    ).not.toContain("Synthetic");
  });
  it("presents stale partial absence as unknown and keeps direct edges separate from transitive paths", async () => {
    fetchMock.mockImplementation(async (path: string) => {
      if (path.includes("membership-paths?")) {
        const body = membershipPathsFixture();
        return {
          ...body,
          snapshot: { ...body.snapshot, freshness: "stale" },
          state: "unknown",
          paths: [],
          truncated: true,
        };
      }
      if (path.includes("/edges?")) return { ...edgePageFixture(), items: [] };
      return routed(path);
    });
    render(<IdentityEvidenceSection {...props} />);
    await chooseSubject();
    fireEvent.click(screen.getByRole("button", { name: "Load stored groups" }));
    fireEvent.change(await screen.findByLabelText("Group identity (stable IDs first)"), {
      target: { value: IDENTITY_GROUP },
    });
    fireEvent.click(screen.getByRole("button", { name: "Inspect selected group's paths" }));
    expect(await screen.findByText("Membership remains unknown")).toBeInTheDocument();
    expect(screen.getByText("No historical path returned")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Load stored direct edges" }));
    expect(await screen.findByText("No direct edge returned on this page")).toBeInTheDocument();
    expect(screen.queryByText("Not a member", { exact: true })).not.toBeInTheDocument();
  });
  it("shows unsupported/unfinalized states without treating their metadata as an empty successful node list", async () => {
    const body = snapshotListFixture();
    body.items[0] = {
      ...body.items[0],
      supported: false,
      contract: "future_v2",
      issuer: null,
      scope_kind: "unsupported",
    };
    fetchMock.mockResolvedValue(body);
    render(<IdentityEvidenceSection {...props} />);
    fireEvent.change(await screen.findByLabelText("Identity snapshot (stable ID)"), {
      target: { value: IDENTITY_SNAPSHOT },
    });
    expect(await screen.findByText("Snapshot contract is unsupported")).toBeInTheDocument();
    expect(screen.queryByLabelText("Subject identity (stable IDs first)")).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
  it("withdraws expired-cursor pages and offers explicit reload without automatically replaying the cursor", async () => {
    fetchMock.mockImplementation(async (path: string) => {
      if (path.includes("cursor=expired"))
        throw new ApiError("Expired continuation", 400, "IDENTITY_CURSOR_INVALID");
      if (path.includes("/nodes?"))
        return { ...nodePageFixture(), next_cursor: "expired", truncated: true };
      return routed(path);
    });
    render(<IdentityEvidenceSection {...props} />);
    await chooseSubject();
    fireEvent.click(screen.getByRole("button", { name: "Next subjects page" }));
    expect(await screen.findByText("Identity page continuation expired or changed")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Selected subject" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Subject identity (stable IDs first)")).not.toBeInTheDocument();
    fireEvent.click(screen.getAllByRole("button", { name: "Reload identity snapshots" })[0]);
    await screen.findByLabelText("Identity snapshot (stable ID)");
    expect(
      fetchMock.mock.calls.filter(([path]) => String(path).includes("cursor=expired")),
    ).toHaveLength(1);
  });
  it("withdraws displayed identity details after a current denial and calls the parent admission boundary", async () => {
    render(<IdentityEvidenceSection {...props} />);
    await chooseSubject();
    fetchMock.mockRejectedValueOnce(new ApiError("Scope denied", 403));
    fireEvent.click(screen.getByRole("button", { name: "Explain selected subject" }));
    expect(await screen.findByText("Identity evidence scope unavailable")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Selected subject" })).not.toBeInTheDocument();
    expect(props.onAccessDenied).toHaveBeenCalledTimes(1);
  });
  it("updates local expiry presentation without making an additional evidence request", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-20T12:00:03Z"));
    const body = snapshotListFixture();
    body.items[0].expires_at = "2026-12-20T12:00:05Z";
    fetchMock.mockImplementation(async (path: string) => {
      if (path.includes("/identity-snapshots?")) return body;
      if (path.includes("/nodes?")) {
        const nodes = nodePageFixture();
        nodes.snapshot.expires_at = body.items[0].expires_at;
        return nodes;
      }
      return routed(path);
    });
    await act(async () => {
      render(<IdentityEvidenceSection {...props} />);
    });
    await act(async () => {
      fireEvent.change(screen.getByLabelText("Identity snapshot (stable ID)"), {
        target: { value: IDENTITY_SNAPSHOT },
      });
    });
    expect(screen.queryByText("Snapshot freshness: Stale")).not.toBeInTheDocument();
    const calls = fetchMock.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2100);
    });
    expect(screen.getByText("Snapshot freshness: Stale")).toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(120_000);
    });
    expect(fetchMock).toHaveBeenCalledTimes(calls);
  });
  it("uses newer validated snapshot quality from detail reads instead of retaining an earlier fresh label", async () => {
    render(<IdentityEvidenceSection {...props} />);
    await chooseSubject();
    const response = identityExplanationFixture();
    response.snapshot.freshness = "clock_questionable";
    fetchMock.mockResolvedValueOnce(response);
    fireEvent.click(screen.getByRole("button", { name: "Explain selected subject" }));
    await waitFor(() => {
      expect(screen.getByText("Snapshot freshness: Clock Questionable")).toBeInTheDocument();
      expect(screen.getByText("Identity evidence does not calculate effective access")).toBeInTheDocument();
    });
  });
});
