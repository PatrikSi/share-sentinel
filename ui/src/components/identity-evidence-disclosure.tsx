import { useEffect, useId, useRef, useState, type ComponentType } from "react";
import { StatePanel } from "@/components/state-panel";
import type { IdentityEvidenceProps } from "@/components/identity-evidence-section";

/** Load public code on intent; every new detail mount performs fresh audited reads. */
export function IdentityEvidenceDisclosure(props: IdentityEvidenceProps) {
  const [Ready, setReady] = useState<ComponentType<IdentityEvidenceProps> | null>(null);
  const [shown, setShown] = useState(false),
    [loading, setLoading] = useState(false),
    [failed, setFailed] = useState(false);
  const mounted = useRef(true),
    sequence = useRef(0),
    id = useId();
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      sequence.current++;
    };
  }, []);
  async function toggle() {
    if (shown) {
      setShown(false);
      return;
    }
    if (Ready) {
      setShown(true);
      return;
    }
    const token = ++sequence.current;
    setLoading(true);
    setFailed(false);
    try {
      const module = await import("@/components/identity-evidence-section");
      if (!mounted.current || sequence.current !== token) return;
      setReady(() => module.IdentityEvidenceSection);
      setShown(true);
    } catch {
      if (mounted.current && sequence.current === token) setFailed(true);
    } finally {
      if (mounted.current && sequence.current === token) setLoading(false);
    }
  }
  return (
    <section aria-labelledby={`${id}-title`} className="access-evidence-section min-w-0">
      <div className="access-evidence-section-heading">
        <div>
          <h3 id={`${id}-title`}>Identity and membership snapshots</h3>
          <p>
            Inspect stable source identities, historical group paths and matching direct permission
            records. This does not infer a current access decision.
          </p>
        </div>
      </div>
      <button
        aria-controls={`${id}-body`}
        aria-expanded={shown}
        className="inventory-button-secondary"
        disabled={loading}
        onClick={() => void toggle()}
        type="button"
      >
        {loading
          ? "Loading identity controls…"
          : shown
            ? "Hide identity details"
            : "Load identity evidence"}
      </button>
      {failed ? (
        <StatePanel
          actions={
            <button
              className="inventory-button-secondary"
              onClick={() => window.location.reload()}
              type="button"
            >
              Reload page
            </button>
          }
          title="Identity controls could not be loaded"
          description="Check connectivity or service deployment, then retry Load identity evidence. No identity API read was started."
          tone="error"
        />
      ) : null}
      <div className="mt-3 min-w-0" id={`${id}-body`}>
        {shown && Ready ? <Ready {...props} /> : null}
      </div>
    </section>
  );
}
