import { Link } from "react-router-dom";
import { policyProvenance } from "@/lib/policy-configuration";

export function PolicyConfigurationProvenance({
  evidence,
  projectId,
  compact = false,
}: {
  evidence: unknown;
  projectId: string;
  compact?: boolean;
}) {
  const record =
    evidence && typeof evidence === "object" && !Array.isArray(evidence)
      ? (evidence as Record<string, unknown>)
      : null;
  const present = !!record && Object.prototype.hasOwnProperty.call(record, "policy_configuration");
  const provenance = present ? policyProvenance(record?.policy_configuration) : null;
  const content = (
    <div className="min-w-0 space-y-2 text-sm">
      {!record ? (
        <p>
          Applied configuration provenance is unavailable. Do not infer the current settings produced
          this occurrence.
        </p>
      ) : !present ? (
        <p>
          Legacy configuration: catalogue version 1, built-in defaults, revision 0. No configuration
          snapshot was recorded with this occurrence.
        </p>
      ) : !provenance ? (
        <p>
          Applied configuration provenance is unavailable or unsupported. Do not infer the current
          settings produced this occurrence.
        </p>
      ) : (
        <>
          <p>
            Applied configuration revision <strong>{provenance.revision}</strong> · catalogue version{" "}
            {provenance.catalogue_version} · rule version {provenance.effective_policy.version}
            {provenance.legacy_default ? " · legacy default interpretation" : ""}.
          </p>
          <p>
            <code>{provenance.effective_policy.id}</code>:{" "}
            {provenance.effective_policy.enabled ? "enabled" : "disabled"}, severity{" "}
            {provenance.effective_policy.severity}
            {provenance.effective_policy.id === "smb.write_observed"
              ? `, minimum observed capabilities ${provenance.effective_policy.thresholds.minimum_allowed_capabilities}`
              : ""}
            .
          </p>
          <dl className="space-y-1 [overflow-wrap:anywhere]">
            <div>
              <dt className="font-semibold">Immutable snapshot</dt>
              <dd>
                <code>{provenance.snapshot_id}</code>
              </dd>
            </div>
            <div>
              <dt className="font-semibold">Configuration hash</dt>
              <dd>
                <code>{provenance.configuration_hash}</code>
              </dd>
            </div>
            <div>
              <dt className="font-semibold">Catalogue hash</dt>
              <dd>
                <code>{provenance.catalogue_hash}</code>
              </dd>
            </div>
          </dl>
        </>
      )}
      <p className="text-xs text-muted">
        Current project settings do not rewrite historical occurrences. Policy version and configuration
        revision have separate meanings.
      </p>
      <Link
        className="text-emerald-800 underline dark:text-emerald-200"
        to={`/projects/${encodeURIComponent(projectId)}/policies`}
      >
        Open current project policy settings
      </Link>
    </div>
  );
  return compact ? (
    <details className="mt-2">
      <summary className="text-sm">Applied policy configuration</summary>
      <div className="mt-2">{content}</div>
    </details>
  ) : (
    <section aria-label="Applied policy configuration" className="monitoring-detail-section">
      <h3 className="mb-2 font-semibold">Applied policy configuration</h3>
      {content}
    </section>
  );
}
