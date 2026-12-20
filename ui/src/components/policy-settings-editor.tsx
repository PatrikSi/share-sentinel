import { POLICY_SEVERITIES, type PolicySetting } from "@/lib/policy-configuration";

export function PolicySettingsEditor({
  policies,
  note,
  disabled,
  changed,
  valid,
  onPolicies,
  onNote,
  onReview,
}: {
  policies: PolicySetting[];
  note: string;
  disabled: boolean;
  changed: boolean;
  valid: boolean;
  onPolicies: (policies: PolicySetting[]) => void;
  onNote: (note: string) => void;
  onReview: () => void;
}) {
  function change(id: string, patch: Partial<PolicySetting>) {
    onPolicies(policies.map((policy) => (policy.id === id ? { ...policy, ...patch } : policy)));
  }
  return (
    <form
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault();
        if (!disabled && changed && valid) onReview();
      }}
    >
      <p className="text-sm text-muted">
        These controls affect future evaluation. Disabling a policy does not resolve existing findings;
        historical occurrences keep the configuration that produced them.
      </p>
      <div className="grid min-w-0 gap-4 xl:grid-cols-2">
        {policies.map((policy) => (
          <fieldset className="workspace-card min-w-0 space-y-3" disabled={disabled} key={policy.id}>
            <legend className="px-1 text-base font-semibold">{policy.title}</legend>
            <p className="text-xs"><code className="break-all">{policy.id}</code><span className="whitespace-nowrap"> · rule version {policy.version}</span></p>
            <p className="text-sm">{policy.description}</p>
            <label className="flex items-center gap-2 text-sm">
              <input
                checked={policy.enabled}
                onChange={(event) => change(policy.id, { enabled: event.target.checked })}
                type="checkbox"
              />
              Enabled: {policy.title}
            </label>
            <label className="block text-sm">
              Severity: {policy.title}
              <select
                className="mt-1 block w-full rounded-md border p-2 dark:bg-slate-900"
                value={policy.severity}
                onChange={(event) =>
                  change(policy.id, { severity: event.target.value as PolicySetting["severity"] })
                }
              >
                {POLICY_SEVERITIES.map((severity) => (
                  <option key={severity} value={severity}>
                    {severity}
                  </option>
                ))}
              </select>
            </label>
            {policy.id === "smb.write_observed" ? (
              <div className="text-sm">
                <label htmlFor="smb-policy-threshold">Minimum observed SMB write capabilities</label>
                <input
                  id="smb-policy-threshold"
                  aria-describedby="smb-policy-threshold-help"
                  className="mt-1 block w-full rounded-md border p-2 dark:bg-slate-900"
                  max={6}
                  min={1}
                  onChange={(event) =>
                    change(policy.id, {
                      thresholds: { minimum_allowed_capabilities: Number(event.target.value) },
                    })
                  }
                  step={1}
                  type="number"
                  value={policy.thresholds.minimum_allowed_capabilities}
                />
                <p className="mt-1 text-xs text-muted" id="smb-policy-threshold-help">
                  1–6 allowed or mixed capability observations. This threshold does not prove that
                  earlier write access ended.
                </p>
              </div>
            ) : (
              <p className="text-xs text-muted">
                Binary evidence rule; no numeric threshold is supported.
              </p>
            )}
            <details className="text-sm">
              <summary>Evidence requirements</summary>
              <ul className="mt-2 list-disc space-y-1 pl-5">
                {policy.evidence_requirements.map((requirement) => (
                  <li key={requirement}>{requirement}</li>
                ))}
              </ul>
            </details>
          </fieldset>
        ))}
      </div>
      <div className="text-sm">
        <label className="font-semibold" htmlFor="policy-publication-note">
          Publication note (optional)
        </label>
        <textarea
          aria-describedby="policy-publication-note-help"
          id="policy-publication-note"
          className="mt-1 block w-full rounded-md border p-2 font-normal dark:bg-slate-900"
          disabled={disabled}
          maxLength={1000}
          onChange={(event) => onNote(event.target.value)}
          rows={3}
          value={note}
        />
        <p className="text-muted" id="policy-publication-note-help">
          {note.length} / 1,000 characters; retained with immutable configuration history.
        </p>
      </div>
      {!valid ? (
        <p className="text-sm text-rose-700 dark:text-rose-300" role="alert">
          Choose an integer SMB threshold from 1 to 6 before previewing or publishing.
        </p>
      ) : null}
      <button
        className="inventory-button-primary"
        disabled={disabled || !changed || !valid}
        type="submit"
      >
        Review policy publication
      </button>
      {!changed ? <p className="text-sm text-muted">No policy changes to publish.</p> : null}
    </form>
  );
}
