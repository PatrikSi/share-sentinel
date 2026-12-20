import { useEffect, useRef, type RefObject } from "react";

import { activateModal } from "@/lib/modal-focus";

/** Provides modal focus management for the right-side evidence/detail sheets. */
export function useModalPanel<T extends HTMLElement>(onClose: () => void, focusKey: string): RefObject<T | null> {
  const panelRef = useRef<T>(null);
  const onCloseRef = useRef(onClose);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    if (!panelRef.current) return;
    return activateModal(panelRef.current, () => onCloseRef.current());
  }, [focusKey]);

  return panelRef;
}
