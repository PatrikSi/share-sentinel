import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { InventoryTable } from "@/components/inventory-table";
import type { InventoryEndpoint, InventoryItem, InventoryResource } from "@/lib/inventory-view";

function context() { return { runs: [], selectedAccessEvidence: null, onFilter: vi.fn(), onCopy: vi.fn(), onAssessment: vi.fn(), onResourceItems: vi.fn(), onAccessEvidence: vi.fn() }; }
const item: InventoryItem = { id: 1, run_id: "run-a", run_name: "Run A", endpoint_key: "host.example.test:445", hostname: "host.example.test", ip: "198.18.0.1", resource_name: "Share", access_level: "readable", access_capabilities: null, share_type: "smb", path: "/folder/a.txt", name: "a.txt", is_dir: false };
const resource: InventoryResource = { id: 2, run_id: "run-a", run_name: "Run A", endpoint_key: "host.example.test:445", hostname: "host.example.test", name: "Synthetic resource", remark: null, access_level: "readable", access_capabilities: null, share_type: "smb", item_count: 7 };
const endpoint: InventoryEndpoint = { id: 3, run_id: "run-a", run_name: "Run A", endpoint_key: "host.example.test:445", ip: "198.18.0.1", hostname: "host.example.test", domain: "SYNTHETIC", smb_signing: "required", resource_count: 1, item_count: 7 };

describe("InventoryTable typed presentation", () => {
  it("keeps item copy/filter/column actions routed through page callbacks", () => {
    const actions = context(), toggle = vi.fn();
    render(<InventoryTable {...actions} tab="items" rows={[item]} columns={["path", "name", "connection"]} onToggleColumn={toggle} />);
    expect(screen.getByRole("table")).toHaveAccessibleName("Files and folders in the selected inventory scope");
    fireEvent.click(screen.getByRole("button", { name: "Filter all results where Path exactly matches /folder/a.txt" }));
    expect(actions.onFilter).toHaveBeenCalledWith("path", "/folder/a.txt", false);
    fireEvent.click(screen.getByRole("button", { name: "Copy Path" }));
    expect(actions.onCopy).toHaveBeenCalledWith("/folder/a.txt", "Path");
    fireEvent.click(screen.getByRole("button", { name: "Hide path column" }));
    expect(toggle).toHaveBeenCalledWith("path");
  });

  it("keeps selected resource evidence explicit and never interprets it as effective access", () => {
    const actions = context();
    render(<InventoryTable {...actions} selectedAccessEvidence={{ runId: "run-a", resourceId: 2, resourceName: resource.name }} tab="resources" rows={[resource]} columns={["name", "access_level", "item_count"]} onToggleColumn={vi.fn()} />);
    expect(screen.getByText(resource.name).closest("tr")).toHaveClass("is-selected");
    fireEvent.click(screen.getByRole("button", { name: /access evidence for Synthetic resource/i }));
    expect(actions.onAccessEvidence).toHaveBeenCalledWith({ runId: "run-a", resourceId: 2, resourceName: resource.name });
    expect(screen.queryByText(/effective access.*allowed/i)).not.toBeInTheDocument();
  });

  it("preserves endpoint connection copy without owning a network action", () => {
    const actions = context();
    render(<InventoryTable {...actions} tab="endpoints" rows={[endpoint]} columns={["endpoint_key", "connection"]} onToggleColumn={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Copy connection path for host.example.test" }));
    expect(actions.onCopy).toHaveBeenCalledWith("\\\\host.example.test", "Connection path");
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("keeps unsafe imported URLs non-clickable in the extracted item cells", () => {
    render(<InventoryTable {...context()} tab="items" rows={[{ ...item, provider: "sharepoint", share_type: "sharepoint", resource_type: "sharepoint_library", web_url: "javascript:alert(1)" }]} columns={["connection", "web_url"]} onToggleColumn={vi.fn()} />);
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    expect(screen.getByText("Unsafe URL blocked")).toBeInTheDocument();
  });
});
