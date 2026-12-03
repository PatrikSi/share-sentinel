import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";

import { Dialog } from "@/components/dialog";
import { useModalPanel } from "@/lib/use-modal-panel";

function Sheet({ onClose }: { onClose: () => void }) {
  const ref = useModalPanel<HTMLDivElement>(onClose, "sheet");
  return <div aria-label="Evidence" ref={ref} role="dialog" tabIndex={-1}><button type="button">Sheet control</button></div>;
}

describe("modal keyboard behavior", () => {
  it("wraps around visible enabled controls and recovers focus from the dialog itself", async () => {
    render(<Dialog onClose={vi.fn()} open title="Review">
      <button type="button">Last visible control</button>
      <button hidden type="button">Hidden</button>
      <div style={{ display: "none" }}><button type="button">CSS hidden</button></div>
      <fieldset disabled><input aria-label="Disabled by fieldset" /></fieldset>
      <button tabIndex={-2} type="button">Outside tab order</button>
    </Dialog>);
    const dialog = screen.getByRole("dialog");
    const close = screen.getByRole("button", { name: "Close dialog" });
    const last = screen.getByRole("button", { name: "Last visible control" });
    await waitFor(() => expect(close).toHaveFocus());
    fireEvent.keyDown(document, { key: "Tab", shiftKey: true });
    expect(last).toHaveFocus();
    fireEvent.keyDown(document, { key: "Tab" });
    expect(close).toHaveFocus();
    dialog.focus();
    fireEvent.keyDown(document, { key: "Tab", shiftKey: true });
    expect(last).toHaveFocus();
  });

  it("contains programmatic focus and restores the opener after closing", async () => {
    function Example() {
      const [open, setOpen] = useState(false);
      return <><button onClick={() => setOpen(true)} type="button">Open</button>
        <Dialog onClose={() => setOpen(false)} open={open} title="Review"><input aria-label="Name" /></Dialog></>;
    }
    render(<Example />);
    const opener = screen.getByRole("button", { name: "Open" });
    opener.focus();
    fireEvent.click(opener);
    const close = screen.getByRole("button", { name: "Close dialog" });
    await waitFor(() => expect(close).toHaveFocus());
    opener.focus();
    expect(close).toHaveFocus();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
  });

  it("keeps collapsed evidence disclosures reachable without focusing their hidden contents", async () => {
    render(<Dialog onClose={vi.fn()} open title="Evidence">
      <details><summary>Assessment provenance</summary><button type="button">Expanded evidence action</button></details>
    </Dialog>);
    const close = screen.getByRole("button", { name: "Close dialog" });
    const summary = screen.getByText("Assessment provenance");
    const details = summary.parentElement!;
    await waitFor(() => expect(close).toHaveFocus());
    fireEvent.keyDown(document, { key: "Tab", shiftKey: true });
    expect(summary).toHaveFocus();
    fireEvent.keyDown(document, { key: "Tab" });
    expect(close).toHaveFocus();
    details.setAttribute("open", "");
    fireEvent.keyDown(document, { key: "Tab", shiftKey: true });
    expect(screen.getByRole("button", { name: "Expanded evidence action" })).toHaveFocus();
  });

  it("lets only the top sheet handle Escape and keeps scroll locked until every modal closes", async () => {
    const originalOverflow = document.body.style.overflow;
    document.body.style.overflow = "scroll";
    function Example() {
      const [sheet, setSheet] = useState(true);
      const [dialog, setDialog] = useState(true);
      return <><Dialog onClose={() => setDialog(false)} open={dialog} title="Parent"><button type="button">Parent control</button></Dialog>
        {sheet ? <Sheet onClose={() => setSheet(false)} /> : null}</>;
    }
    const view = render(<Example />);
    await waitFor(() => expect(screen.getByRole("button", { name: "Sheet control" })).toHaveFocus());
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Evidence" })).not.toBeInTheDocument();
    expect(screen.getByRole("dialog", { name: "Parent" })).toBeInTheDocument();
    expect(document.body.style.overflow).toBe("hidden");
    expect(within(screen.getByRole("dialog")).getByRole("button", { name: "Close dialog" })).toHaveFocus();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(document.body.style.overflow).toBe("scroll");
    view.unmount();
    document.body.style.overflow = originalOverflow;
  });

  it("prioritizes nested dialogs even when child effects register first", async () => {
    const outerClose = vi.fn();
    const innerClose = vi.fn();
    render(<Dialog onClose={outerClose} open title="Outer">
      <Dialog onClose={innerClose} open title="Inner"><input aria-label="Inner field" /></Dialog>
    </Dialog>);
    const inner = screen.getByRole("dialog", { name: "Inner" });
    await waitFor(() => expect(within(inner).getByRole("button", { name: "Close dialog" })).toHaveFocus());
    fireEvent.keyDown(document, { key: "Escape" });
    expect(innerClose).toHaveBeenCalledOnce();
    expect(outerClose).not.toHaveBeenCalled();
  });
});
