type Modal = {
  element: HTMLElement;
  previousFocus: HTMLElement | null;
};

const modals: Modal[] = [];
let previousOverflow = "";

function topModal(): Modal | undefined {
  let top = modals.at(-1);
  // Child effects may register before their parent dialog's effect.
  for (const modal of modals) {
    if (top?.element.contains(modal.element)) top = modal;
  }
  return top;
}

function focusableElements(container: HTMLElement): HTMLElement[] {
  return Array.from(container.querySelectorAll<HTMLElement>(
    "a[href], area[href], button, input, select, textarea, summary, [tabindex]",
  )).filter((element) => {
    const isSummary = element.tagName === "SUMMARY" && element.parentElement?.tagName === "DETAILS"
      && Array.from(element.parentElement.children).find((child) => child.tagName === "SUMMARY") === element;
    if ((!isSummary && element.tabIndex < 0) || (element.hasAttribute("tabindex") && element.tabIndex < 0)
      || element.matches(":disabled") || element.closest("[hidden], [inert], [aria-hidden='true']")) return false;
    for (let ancestor: HTMLElement | null = element; ancestor; ancestor = ancestor.parentElement) {
      if (ancestor.tagName === "DETAILS" && !ancestor.hasAttribute("open")) {
        const summary = Array.from(ancestor.children).find((child) => child.tagName === "SUMMARY");
        if (!summary?.contains(element)) return false;
      }
      const style = window.getComputedStyle(ancestor);
      if (style.display === "none" || style.visibility === "hidden" || style.visibility === "collapse") return false;
      if (ancestor === container) break;
    }
    return true;
  });
}

function focusFirst(modal: Modal) {
  (focusableElements(modal.element)[0] || modal.element).focus();
}

/** Keep focus and scroll ownership with the foremost open dialog or sheet. */
export function activateModal(element: HTMLElement, onClose: () => void): () => void {
  const modal = {
    element,
    previousFocus: document.activeElement instanceof HTMLElement ? document.activeElement : null,
  };
  if (modals.length === 0) previousOverflow = document.body.style.overflow;
  modals.push(modal);
  document.body.style.overflow = "hidden";

  const focusTimer = window.setTimeout(() => {
    if (topModal() === modal) focusFirst(modal);
  }, 0);

  const handleKeyDown = (event: KeyboardEvent) => {
    if (event.defaultPrevented || topModal() !== modal) return;
    if (event.key === "Escape") {
      event.preventDefault();
      onClose();
      return;
    }
    if (event.key !== "Tab") return;
    const focusable = focusableElements(element);
    const first = focusable[0];
    const last = focusable.at(-1);
    const active = document.activeElement;
    if (!first || !last) {
      event.preventDefault();
      element.focus();
    } else if (!element.contains(active) || active === element) {
      event.preventDefault();
      (event.shiftKey ? last : first).focus();
    } else if (event.shiftKey && active === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && active === last) {
      event.preventDefault();
      first.focus();
    }
  };

  const handleFocus = (event: FocusEvent) => {
    if (topModal() === modal && event.target instanceof Node && !element.contains(event.target)) focusFirst(modal);
  };
  document.addEventListener("keydown", handleKeyDown);
  document.addEventListener("focusin", handleFocus);

  return () => {
    const wasTop = topModal() === modal;
    window.clearTimeout(focusTimer);
    document.removeEventListener("keydown", handleKeyDown);
    document.removeEventListener("focusin", handleFocus);
    modals.splice(modals.indexOf(modal), 1);
    if (modals.length === 0) document.body.style.overflow = previousOverflow;
    if (!wasTop) return;
    const remaining = topModal();
    if (modal.previousFocus?.isConnected && (!remaining || remaining.element.contains(modal.previousFocus))) {
      modal.previousFocus.focus();
    } else if (remaining) {
      focusFirst(remaining);
    }
  };
}
