import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { Dialog } from "@/components/dialog";
import { PolicyConfigurationHistory } from "@/components/policy-configuration-history";
import { PolicyPreviewPanel } from "@/components/policy-preview-panel";
import { PolicySettingsEditor } from "@/components/policy-settings-editor";
import { StatePanel } from "@/components/state-panel";
import { StatusBanner } from "@/components/status-banner";
import { useDashboardWorkspace } from "@/lib/dashboard-workspace";
import { usePolicySettings, type PolicyPublication } from "@/lib/use-policy-settings";

type Intent =
  | { kind: "reload" }
  | { kind: "rebase" }
  | { kind: "publication"; revision: number; request: PolicyPublication };
export function ProjectPoliciesPage() {
  const { projectId } = useParams<{ projectId: string }>();
  const { selectedProjectName } = useDashboardWorkspace();
  const model = usePolicySettings(projectId);
  const [intent, setIntent] = useState<Intent | null>(null);
  useEffect(() => {
    setIntent(null);
  }, [model.permission.key, model.admissionWithdrawn]);
  const heading = (
    <header className="workspace-header">
      <div className="min-w-0">
        <p className="text-xs font-semibold uppercase tracking-wide text-muted">
          Project policy configuration
        </p>
        <h1 className="mt-1 text-2xl font-semibold">Policy settings</h1>
        <p className="mt-1 text-sm text-muted [overflow-wrap:anywhere]">
          {selectedProjectName || "Project"} · Built-in rules, immutable revisions and bounded
          retained-evidence previews.
        </p>
      </div>
    </header>
  );
  if (!projectId)
    return (
      <section className="workspace">
        {heading}
        <div className="workspace-section">
          <StatePanel
            title="Project required"
            description="Select a project before viewing policy settings."
            tone="warning"
          />
        </div>
      </section>
    );
  if (!model.admitted)
    return (
      <section className="workspace">
        {heading}
        <div className="workspace-section">
          <StatePanel
            title={
              model.permission.error || model.admissionWithdrawn
                ? "Policy permissions unavailable"
                : "Checking policy permissions"
            }
            description={
              model.admissionWithdrawn
                ? "Project access changed or this project is unavailable. Private settings, history and draft were cleared. Recheck current permissions before retrying."
                : model.permission.error ||
                  "Checking the current project role before reading policy settings."
            }
            tone={model.permission.error || model.admissionWithdrawn ? "error" : "neutral"}
            actions={
              model.permission.error || model.admissionWithdrawn ? (
                <button className="inventory-button-primary" onClick={model.reload} type="button">
                  Retry policy permissions
                </button>
              ) : null
            }
          />
        </div>
      </section>
    );
  const configuration = model.configuration;
  const busyPreview =
    model.previewState.status === "loading" || model.previewState.status === "refreshing";
  const historyLoading =
    model.historyState.status === "loading" || model.historyState.status === "refreshing";
  const rollbackRevision =
    intent?.kind === "publication" && intent.request.kind === "rollback"
      ? intent.request.revision
      : null;
  const selectedHistory =
    rollbackRevision === null
      ? null
      : model.history?.items.find((row) => row.revision === rollbackRevision);
  return (
    <section className="workspace min-w-0">
      {heading}
      <div className="workspace-section min-w-0 space-y-4">
        <div className="flex flex-wrap gap-2">
          <button
            className="inventory-toolbar-button"
            disabled={model.mutating}
            onClick={() =>
              model.changed || !!model.note ? setIntent({ kind: "reload" }) : model.reload()
            }
            type="button"
          >
            Reload current policy settings
          </button>
          {configuration && configuration.revision > 0 && model.permission.admin ? (
            <button
              className="inventory-toolbar-button"
              disabled={!model.canWrite}
              onClick={() =>
                setIntent({
                  kind: "publication",
                  revision: configuration.revision,
                  request: { kind: "rollback", revision: 0 },
                })
              }
              type="button"
            >
              Review return to built-in defaults
            </button>
          ) : null}
        </div>
        {!model.permission.admin ? (
          <StatusBanner title="Read-only project policy settings">
            Viewer and operator sessions can read configuration and history. Only a current project
            administrator session can publish, roll back or preview.
          </StatusBanner>
        ) : null}
        {model.mutating ? (
          <p className="text-sm" role="status">
            Policy publication is pending. Further publications are paused; leaving the page may make its
            outcome uncertain.
          </p>
        ) : null}
        {model.error ? (
          <StatusBanner
            title={
              model.reloadRequired
                ? "Reload required before further publication"
                : "Policy publication rejected"
            }
            tone="error"
          >
            {model.error}
          </StatusBanner>
        ) : null}
        {model.info ? <StatusBanner tone="success">{model.info}</StatusBanner> : null}
        {model.draftOutdated ? (
          <StatusBanner title="Unpublished draft retained for review" tone="warning">
            <p>
              This draft is based on revision {model.draftRevision}; the current server revision is{" "}
              {configuration?.revision}. Its partial changes and note were preserved. Review them against
              the current revision before previewing or publishing.
            </p>
            <button
              className="inventory-toolbar-button mt-3"
              disabled={!model.canRebase}
              onClick={() => setIntent({ kind: "rebase" })}
              type="button"
            >
              Review retained draft against current revision
            </button>
          </StatusBanner>
        ) : null}
        {model.configurationState.status === "stale" ? (
          <StatusBanner title="Policy configuration is stale" tone="warning">
            {model.configurationState.error} Reload current settings before previewing or publishing.
            Retained values are displayed only for reference.
          </StatusBanner>
        ) : null}
        {configuration ? (
          <>
            <section
              aria-label="Current policy configuration"
              className="workspace-card min-w-0 space-y-2 text-sm"
            >
              <h2 className="text-lg font-semibold">Current revision {configuration.revision}</h2>
              <p>
                {configuration.revision === 0
                  ? "Implicit built-in defaults; no publication is required to use them."
                  : `Published ${configuration.updated_at ? new Date(configuration.updated_at).toLocaleString() : "at an unavailable time"}.`}{" "}
                Catalogue version {configuration.catalogue_version}; individual rule versions remain
                distinct from this configuration revision.
              </p>
              <details>
                <summary>Configuration identifiers</summary>
                <dl className="mt-2 space-y-2 [overflow-wrap:anywhere]">
                  <div>
                    <dt className="font-semibold">Configuration hash</dt>
                    <dd>
                      <code>{configuration.configuration_hash}</code>
                    </dd>
                  </div>
                  <div>
                    <dt className="font-semibold">Catalogue hash</dt>
                    <dd>
                      <code>{configuration.catalogue_hash}</code>
                    </dd>
                  </div>
                </dl>
              </details>
              <p className="text-muted">
                Each new job freezes a configuration at its first validated claim. In-progress jobs and
                retries keep their existing snapshot. Existing findings are not automatically resolved by
                disabling a policy.
              </p>
            </section>
            <PolicySettingsEditor
              policies={model.policies}
              note={model.note}
              disabled={!model.canWrite}
              changed={model.changed}
              valid={model.valid}
              onPolicies={model.setPolicies}
              onNote={model.setNote}
              onReview={() =>
                setIntent({
                  kind: "publication",
                  revision: configuration.revision,
                  request: { kind: "publish", policies: model.overrides },
                })
              }
            />
            {model.permission.admin ? (
              <PolicyPreviewPanel
                kind={model.kind}
                subjectId={model.subjectId}
                options={model.options}
                optionError={model.optionsState.error}
                optionsLoading={
                  model.optionsState.status === "loading" || model.optionsState.status === "refreshing"
                }
                loading={busyPreview}
                error={model.previewError}
                disabled={!model.canWrite || !model.valid}
                result={model.previewResult}
                onKind={model.setKind}
                onSubject={model.setSubjectId}
                onLoadOptions={() => void model.loadOptions()}
                onPreview={() => void model.preview()}
              />
            ) : null}
          </>
        ) : (
          <StatePanel
            title={
              model.configurationState.error || model.reloadRequired
                ? "Policy configuration unavailable"
                : "Loading policy configuration"
            }
            description={
              model.configurationState.error ||
              (model.reloadRequired
                ? "Reload to reconcile the server revision before another publication. Invalid stored configuration requires operator investigation; defaults are not substituted silently."
                : "Fetching the current project configuration. Unknown settings are not treated as built-in defaults.")
            }
            tone={model.configurationState.error ? "error" : "neutral"}
          />
        )}
        <PolicyConfigurationHistory
          history={model.history}
          currentRevision={configuration?.revision ?? -1}
          loading={historyLoading}
          error={model.historyState.error}
          disabled={!model.canWrite}
          page={model.historyPage}
          previous={model.hasPrevious}
          onPrevious={model.previousHistory}
          onNext={model.nextHistory}
          onReload={model.reloadHistory}
          onRollback={(revision) => {
            if (configuration)
              setIntent({
                kind: "publication",
                revision: configuration.revision,
                request: { kind: "rollback", revision },
              });
          }}
        />
      </div>
      <Dialog
        open={!!intent}
        title={
          intent?.kind === "reload"
            ? "Discard draft and reload?"
            : intent?.kind === "rebase"
              ? "Review retained partial draft"
              : "Review policy publication"
        }
        description={
          intent?.kind === "reload"
            ? "Reloading checks permissions again and replaces the current unpublished draft."
            : intent?.kind === "rebase"
              ? "Retain only your original partial changes against the freshly read configuration."
              : "Confirm the exact project, base revision and future evaluation changes."
        }
        onClose={() => setIntent(null)}
        footer={
          <>
            <button className="inventory-toolbar-button" onClick={() => setIntent(null)} type="button">
              Cancel
            </button>
            <button
              className="inventory-button-primary"
              disabled={
                intent?.kind === "rebase"
                  ? !model.canRebase
                  : intent?.kind === "publication" &&
                    (!model.canWrite || intent.revision !== configuration?.revision)
              }
              onClick={() => {
                const captured = intent;
                setIntent(null);
                if (captured?.kind === "reload") model.reload();
                else if (captured?.kind === "rebase") model.rebaseDraft();
                else if (
                  captured?.kind === "publication" &&
                  captured.revision === configuration?.revision
                )
                  void model.publish(captured.request);
              }}
              type="button"
            >
              {intent?.kind === "reload"
                ? "Discard draft and reload"
                : intent?.kind === "rebase"
                  ? "Retain partial draft on current revision"
                  : "Confirm policy publication"}
            </button>
          </>
        }
      >
        {intent?.kind === "reload" ? (
          <p className="text-sm">
            Unsaved policy changes and the publication note will be discarded. No configuration is
            published.
          </p>
        ) : intent?.kind === "rebase" ? (
          <div className="space-y-3 text-sm">
            <p>
              Move the draft from revision {model.draftRevision} to the current revision{" "}
              {configuration?.revision}. Only the following original partial changes are retained;
              unrelated current server settings are preserved.
            </p>
            <ul className="space-y-2">
              {model.overrides.map((policy) => (
                <li key={policy.id}>
                  <code>{policy.id}</code>
                  {policy.enabled !== undefined ? ` · ${policy.enabled ? "enable" : "disable"}` : ""}
                  {policy.severity ? ` · severity ${policy.severity}` : ""}
                  {policy.thresholds
                    ? ` · minimum observed capabilities ${policy.thresholds.minimum_allowed_capabilities}`
                    : ""}
                </li>
              ))}
            </ul>
            <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">
              Publication note retained: {model.note || "No note supplied"}.
            </p>
            <p>No configuration is published. Preview and review publication again after this step.</p>
          </div>
        ) : intent?.kind === "publication" ? (
          <div className="space-y-3 text-sm">
            <p className="[overflow-wrap:anywhere]">
              Project: <strong>{selectedProjectName || "Project"}</strong> <code>{projectId}</code>.
            </p>
            <p>
              Expected current revision: <strong>{intent.revision}</strong>. Success creates revision{" "}
              {intent.revision + 1}; no automatic retry is made.
            </p>
            {intent.request.kind === "rollback" ? (
              <>
                <p>
                  Restore the effective policy settings from revision{" "}
                  <strong>{intent.request.revision}</strong>
                  {intent.request.revision === 0 ? " (built-in catalogue version 1 defaults)" : ""}. This
                  publishes a new revision and replaces the current draft only after success.
                </p>
                {selectedHistory ? (
                  <ul className="space-y-1">
                    {selectedHistory.policies.map((policy) => (
                      <li key={policy.id}>
                        <code>{policy.id}</code>: {policy.enabled ? "enabled" : "disabled"},{" "}
                        {policy.severity}
                        {policy.id === "smb.write_observed"
                          ? `, minimum observed capabilities ${policy.thresholds.minimum_allowed_capabilities}`
                          : ""}
                      </li>
                    ))}
                  </ul>
                ) : null}
              </>
            ) : (
              <ul className="space-y-2">
                {intent.request.policies.map((policy) => (
                  <li key={policy.id}>
                    <code>{policy.id}</code>
                    <ul className="list-disc pl-5">
                      {policy.enabled !== undefined ? (
                        <li>{policy.enabled ? "Enable" : "Disable"} future evaluation</li>
                      ) : null}
                      {policy.severity ? <li>Severity: {policy.severity}</li> : null}
                      {policy.thresholds ? (
                        <li>
                          Minimum observed SMB write capabilities:{" "}
                          {policy.thresholds.minimum_allowed_capabilities}
                        </li>
                      ) : null}
                    </ul>
                  </li>
                ))}
              </ul>
            )}
            <p>
              Existing findings and historical occurrence evidence are not rewritten. In-progress jobs
              retain their frozen configuration.
            </p>
            <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">
              Publication note: {model.note || "No note supplied"}
            </p>
          </div>
        ) : null}
      </Dialog>
    </section>
  );
}
