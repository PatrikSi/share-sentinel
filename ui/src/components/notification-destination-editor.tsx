import { type FormEvent, useState } from "react";

import type { NotificationDestination, NotificationKind, NotificationStatus } from "@/lib/notifications";

export function NotificationDestinationEditor({
  destination,
  status,
  disabled,
  stale,
  onSave,
  onCancel,
}: {
  destination: NotificationDestination | null;
  status: NotificationStatus;
  disabled: boolean;
  stale: boolean;
  onSave: (value: { label: string; kind: NotificationKind; target?: string }) => void;
  onCancel: () => void;
}) {
  const [label, setLabel] = useState(destination?.label || "");
  const [kind, setKind] = useState<NotificationKind>(
    destination?.kind || (status.webhook_configured ? "webhook" : "email"),
  );
  const [target, setTarget] = useState("");
  const [validation, setValidation] = useState<string | null>(null);
  const transportReady = kind === "webhook" ? status.webhook_configured : status.email_configured;
  const targetAllowed = status.encryption_configured && transportReady;
  const changed = !destination || label.trim() !== destination.label || !!target.trim();
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (disabled || stale || !changed || (!destination && !targetAllowed)) return;
    if (!label.trim() || /[\x00-\x1f\x7f]/.test(label)) {
      setValidation("Enter a visible destination label without control characters.");
      return;
    }
    if (kind === "webhook" && target.trim()) {
      try {
        const url = new URL(target.trim());
        if (url.protocol !== "https:" || url.username || url.password) throw new Error("Invalid target");
      } catch {
        setValidation(
          "Use an HTTPS webhook URL without embedded credentials. The server verifies the approved host and address policy.",
        );
        return;
      }
    }
    setValidation(null);
    onSave({ label: label.trim(), kind, ...(target.trim() ? { target: target.trim() } : {}) });
  }
  return (
    <section
      aria-label={destination ? "Edit notification destination" : "Add notification destination"}
      className="workspace-card space-y-3"
    >
      <h2 className="text-lg font-semibold">
        {destination ? `Edit ${destination.label}` : "Add destination"}
      </h2>
      <p className="text-sm text-muted">
        Only operator-approved HTTPS webhook hosts or email domains are accepted. Full targets are never
        returned by the read API.
      </p>
      {stale ? (
        <p className="text-sm font-semibold text-amber-800 dark:text-amber-200" role="alert">
          This destination changed. Reload current configuration before saving; your draft has not been
          submitted.
        </p>
      ) : null}
      {validation ? (
        <p className="text-sm text-rose-700 dark:text-rose-300" role="alert">
          {validation}
        </p>
      ) : null}
      <form autoComplete="off" className="space-y-3" onSubmit={submit}>
        <fieldset className="grid min-w-0 gap-3 md:grid-cols-2" disabled={disabled || stale}>
          <label className="text-sm">
            Destination label
            <input
              className="mt-1 w-full rounded-md border p-2 dark:bg-slate-900"
              maxLength={120}
              onChange={(event) => setLabel(event.target.value)}
              required
              value={label}
            />
          </label>
          <label className="text-sm">
            Delivery type
            <select
              className="mt-1 w-full rounded-md border p-2 dark:bg-slate-900"
              disabled={!!destination}
              onChange={(event) => {
                setKind(event.target.value as NotificationKind);
                setTarget("");
              }}
              value={kind}
            >
              <option value="webhook">HTTPS webhook</option>
              <option value="email">Email</option>
            </select>
          </label>
          <label className="text-sm md:col-span-2">
            {kind === "webhook" ? "Webhook URL" : "Email recipient"}
            {destination ? " (leave blank to keep current target)" : ""}
            <input
              autoCapitalize="off"
              autoComplete="off"
              className="mt-1 w-full rounded-md border p-2 dark:bg-slate-900"
              disabled={!targetAllowed}
              inputMode={kind === "webhook" ? "url" : "email"}
              maxLength={2048}
              onChange={(event) => setTarget(event.target.value)}
              placeholder={
                destination
                  ? destination.target_hint
                  : kind === "webhook"
                    ? "https://approved.example/notifications"
                    : "alerts@approved.example"
              }
              required={!destination}
              spellCheck={false}
              type={kind === "webhook" ? "url" : "email"}
              value={target}
            />
          </label>
        </fieldset>
        {!targetAllowed ? (
          <p className="text-sm text-amber-800 dark:text-amber-200">
            An operator must configure encryption and the selected delivery transport before targets can be
            added or replaced.
          </p>
        ) : null}
        <p className="text-sm text-muted">
          {destination
            ? "Saving any configuration change cancels queued/retry deliveries for the old revision. A send already in flight cannot be recalled."
            : "New destinations receive future events. Historical events are not replayed. A webhook signing secret is displayed once after creation."}
        </p>
        <div className="flex flex-wrap gap-2">
          <button
            className="inventory-button-primary"
            disabled={disabled || stale || !changed || (!destination && !targetAllowed)}
            type="submit"
          >
            {destination ? "Review destination changes" : "Create destination"}
          </button>
          <button className="inventory-toolbar-button" disabled={disabled} onClick={onCancel} type="button">
            Cancel
          </button>
        </div>
      </form>
    </section>
  );
}
