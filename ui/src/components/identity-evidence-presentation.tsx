import { useState } from "react";
import { copyText } from "@/lib/clipboard";
import { humanizeEvidenceValue } from "@/lib/access-evidence";
import type {
  IdentityEdgePage,
  IdentityEvidencePath,
  IdentityNode,
  IdentityResourceExplanation,
  IdentitySnapshot,
} from "@/lib/identity-evidence";
import { StatePanel } from "@/components/state-panel";
import { StatusBanner } from "@/components/status-banner";

const codeClass = "block min-w-0 max-w-full break-all text-xs";
const factsClass =
  "grid min-w-0 gap-3 text-xs sm:grid-cols-2 [&_dt]:font-semibold [&_dt]:text-slate-600 dark:[&_dt]:text-slate-300 [&_dd]:mt-1 [&_dd]:min-w-0 [&_dd]:break-words";
export function IdentityLimitations({ items }: { items: string[] }) {
  return items.length ? (
    <details className="access-evidence-provenance-disclosure">
      <summary>Coverage limitations ({items.length})</summary>
      <ul className="mt-2 list-disc space-y-1 pl-5 text-xs">
        {items.map((item, index) => (
          <li className="break-words" key={`${item}:${index}`}>
            {humanizeEvidenceValue(item)}
          </li>
        ))}
      </ul>
    </details>
  ) : null;
}
function timestamp(value: string | null) {
  return value ? new Date(value).toLocaleString() : "Not recorded";
}
export function IdentitySnapshotSummary({ snapshot, now }: { snapshot: IdentitySnapshot; now: number }) {
  const freshness =
    snapshot.freshness === "fresh" && Date.parse(snapshot.expires_at) <= now
      ? "stale"
      : snapshot.freshness;
  const incomplete =
    snapshot.state !== "complete" ||
    snapshot.semantic_completeness !== "complete" ||
    snapshot.consumed_retrieval !== "complete" ||
    !snapshot.run_reconciliation_confirmed ||
    !snapshot.temporal_valid;
  return (
    <article className="access-evidence-assessment min-w-0">
      <header>
        <div>
          <h4>
            {snapshot.provider === "entra_id" ? "Entra identity snapshot" : "Windows SID snapshot"}
          </h4>
          <code className={codeClass}>{snapshot.id}</code>
          <p>
            Uploader-declared provider origin; the application does not verify the truth of a directory
            assertion.
          </p>
        </div>
      </header>
      {freshness !== "fresh" ? (
        <StatusBanner tone="warning" title={`Snapshot freshness: ${humanizeEvidenceValue(freshness)}`}>
          <p>
            Paths are historical observations. Stale, questionable or unknown coverage cannot establish a
            current absence or access decision.
          </p>
        </StatusBanner>
      ) : null}
      {incomplete ? (
        <StatusBanner tone="warning" title="Identity coverage is incomplete">
          <p>
            Missing observations remain unknown. Retrieval success and reported semantic completeness are
            separate.
          </p>
        </StatusBanner>
      ) : null}
      {snapshot.scope_kind === "windows_token" ? (
        <StatusBanner tone="warning" title="Local Windows process token only">
          <p>
            This snapshot does not describe the remote SMB token and cannot establish remote SMB
            membership or access. Disabled and deny-only token flags cannot strengthen allow evidence.
          </p>
        </StatusBanner>
      ) : null}
      <dl className={factsClass}>
        <div>
          <dt>Source snapshot key</dt>
          <dd>
            <code className={codeClass}>{snapshot.snapshot_key}</code>
          </dd>
        </div>
        <div>
          <dt>Issuer scope</dt>
          <dd>
            {snapshot.issuer ? (
              <>
                {humanizeEvidenceValue(snapshot.issuer.namespace)}
                <code className={codeClass}>{snapshot.issuer.id}</code>
                {snapshot.issuer.cloud ? <span>Cloud: {snapshot.issuer.cloud}</span> : null}
              </>
            ) : (
              "Unknown"
            )}
          </dd>
        </div>
        <div>
          <dt>Freshness from read and expiry</dt>
          <dd>
            {humanizeEvidenceValue(freshness)}
            {freshness !== snapshot.freshness ? (
              <small className="block">
                Server last reported {humanizeEvidenceValue(snapshot.freshness)}; the browser clock is
                now beyond the declared expiry.
              </small>
            ) : null}
          </dd>
        </div>
        <div>
          <dt>Source scope</dt>
          <dd>{humanizeEvidenceValue(snapshot.scope_kind)}</dd>
        </div>
        <div>
          <dt>Observation as of</dt>
          <dd>{timestamp(snapshot.as_of)}</dd>
        </div>
        <div>
          <dt>Expires at</dt>
          <dd>{timestamp(snapshot.expires_at)}</dd>
        </div>
        <div>
          <dt>Collection interval</dt>
          <dd>
            {timestamp(snapshot.started_at)} — {timestamp(snapshot.completed_at)}
          </dd>
        </div>
        <div>
          <dt>State / stored state</dt>
          <dd>
            {humanizeEvidenceValue(snapshot.state)} / {humanizeEvidenceValue(snapshot.stored_state)}
          </dd>
        </div>
        <div>
          <dt>Declared / consumed retrieval</dt>
          <dd>
            {humanizeEvidenceValue(snapshot.declared_retrieval)} /{" "}
            {humanizeEvidenceValue(snapshot.consumed_retrieval)}
          </dd>
        </div>
        <div>
          <dt>Declared / consumed semantic completeness</dt>
          <dd>
            {humanizeEvidenceValue(snapshot.declared_semantic_completeness)} /{" "}
            {humanizeEvidenceValue(snapshot.semantic_completeness)}
          </dd>
        </div>
        <div>
          <dt>Stored nodes / edges</dt>
          <dd>
            {snapshot.node_count.toLocaleString()} / {snapshot.edge_count.toLocaleString()}
          </dd>
        </div>
        <div>
          <dt>Consumer errors</dt>
          <dd>{snapshot.consumer_errors.toLocaleString()}</dd>
        </div>
        <div>
          <dt>Run reconciliation</dt>
          <dd>{snapshot.run_reconciliation_confirmed ? "Confirmed" : "Unconfirmed"}</dd>
        </div>
        <div>
          <dt>Source clock quality</dt>
          <dd>{snapshot.temporal_valid ? "Within declared temporal contract" : "Unconfirmed"}</dd>
        </div>
        <div className="sm:col-span-2">
          <dt>Consumer digest</dt>
          <dd>
            {snapshot.digest ? <code className={codeClass}>{snapshot.digest}</code> : "Not finalized"}
          </dd>
        </div>
      </dl>
      {snapshot.root_keys.length ? (
        <details className="access-evidence-provenance-disclosure">
          <summary>Declared root identities ({snapshot.root_keys.length})</summary>
          <ul className="mt-2 space-y-2">
            {snapshot.root_keys.map((key) => (
              <li key={key}>
                <code className={codeClass}>{key}</code>
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      <IdentityLimitations items={snapshot.limitations} />
      <details className="access-evidence-provenance-disclosure">
        <summary>Uploader-declared provenance</summary>
        <pre
          aria-label="Uploader-declared snapshot metadata"
          className="mt-2 max-h-48 min-w-0 overflow-auto whitespace-pre-wrap break-all rounded border border-slate-300 p-3 text-xs dark:border-slate-700"
          role="region"
          tabIndex={0}
        >
          {JSON.stringify(snapshot.provenance, null, 2)}
        </pre>
      </details>
    </article>
  );
}

export function IdentityNodeSummary({ node, label }: { node: IdentityNode; label: string }) {
  const [copy, setCopy] = useState<{ key: string; message: string } | null>(null);
  async function copyKey() {
    try {
      await copyText(node.identity_key);
      setCopy({ key: node.identity_key, message: "Identity key copied." });
    } catch {
      setCopy({ key: node.identity_key, message: "Copy unavailable; select the key manually." });
    }
  }
  return (
    <div className="min-w-0 rounded-md border border-slate-300 p-3 dark:border-slate-700">
      <div className="flex min-w-0 flex-wrap items-start justify-between gap-2">
        <h5 className="text-xs font-semibold">{label}</h5>
        <button
          aria-label={`Copy key for ${label.toLowerCase()}`}
          className="inventory-button-secondary"
          onClick={() => void copyKey()}
          type="button"
        >
          Copy key
        </button>
      </div>
      <code className={`${codeClass} mt-2`}>{node.identity_key}</code>
      <code className={`${codeClass} mt-1`}>{node.native_id}</code>
      {node.display_name ? (
        <p className="mt-1 break-words text-xs text-slate-600 dark:text-slate-300">
          Display label: {node.display_name}
        </p>
      ) : null}
      <dl className={`${factsClass} mt-3`}>
        <div>
          <dt>Kind / namespace</dt>
          <dd>
            {humanizeEvidenceValue(node.kind)} / {humanizeEvidenceValue(node.namespace)}
          </dd>
        </div>
        <div>
          <dt>Authority</dt>
          <dd>
            <code className={codeClass}>{node.authority}</code>
          </dd>
        </div>
      </dl>
      {node.attributes.enabled !== undefined || node.attributes.deny_only !== undefined ? (
        <p className="mt-2 text-xs">
          Recorded token flags: enabled{" "}
          {node.attributes.enabled === undefined ? "unknown" : String(node.attributes.enabled)};
          deny-only{" "}
          {node.attributes.deny_only === undefined ? "unknown" : String(node.attributes.deny_only)}.
        </p>
      ) : null}
      {copy?.key === node.identity_key ? (
        <p className="mt-2 text-xs" role="status">
          {copy.message}
        </p>
      ) : null}
    </div>
  );
}

export function IdentityPathsView({ paths }: { paths: IdentityEvidencePath[] }) {
  if (!paths.length)
    return (
      <StatePanel
        title="No historical path returned"
        description="No path is shown in this bounded response. This is not a current nonmembership or denied-access conclusion."
      />
    );
  return (
    <div className="space-y-3">
      {paths.map((path, index) => (
        <article
          className="min-w-0 rounded-md border border-slate-300 p-3 dark:border-slate-700"
          key={`${path.edge_keys.join(":")}:${index}`}
        >
          <h5 className="text-sm font-semibold">
            Historical path {index + 1} · {path.edges.length} recorded edge
            {path.edges.length === 1 ? "" : "s"}
          </h5>
          <p className="mt-1 text-xs text-slate-600 dark:text-slate-300">
            Subject followed by recorded parent groups. Each edge is a stored observation, not a current
            authorization decision.
          </p>
          {path.token_attributes_restrict_allow ? (
            <p className="mt-2 text-xs font-semibold text-amber-900 dark:text-amber-200">
              Disabled or deny-only token attributes restrict interpretation; they do not strengthen
              allow evidence.
            </p>
          ) : null}
          <ol className="mt-3 space-y-3">
            {path.nodes.map((node, ordinal) => (
              <li className="min-w-0 text-xs" key={`${node.identity_key}:${ordinal}`}>
                <span className="font-semibold">
                  {ordinal === 0 ? "Subject" : `Parent group ${ordinal}`}
                </span>
                <code className={codeClass}>{node.identity_key}</code>
                <code className={codeClass}>{node.native_id}</code>
                {node.display_name ? (
                  <span className="block break-words text-slate-600 dark:text-slate-300">
                    Display label: {node.display_name}
                  </span>
                ) : null}
                {ordinal > 0 ? (
                  <span className="block">
                    Stored edge: {humanizeEvidenceValue(path.edges[ordinal - 1].semantics)}
                  </span>
                ) : null}
              </li>
            ))}
          </ol>
          <details className="mt-3 text-xs">
            <summary className="cursor-pointer font-semibold">
              Recorded edge keys and token flags
            </summary>
            <ul className="mt-2 space-y-2">
              {path.edges.map((edge) => (
                <li key={edge.edge_key}>
                  <code className={codeClass}>{edge.edge_key}</code>
                  <span>
                    Enabled:{" "}
                    {edge.attributes.enabled === undefined
                      ? "not recorded"
                      : String(edge.attributes.enabled)}
                    ; deny-only:{" "}
                    {edge.attributes.deny_only === undefined
                      ? "not recorded"
                      : String(edge.attributes.deny_only)}
                  </span>
                </li>
              ))}
            </ul>
          </details>
        </article>
      ))}
    </div>
  );
}

export function IdentityExplanationView({ value }: { value: IdentityResourceExplanation }) {
  return (
    <div className="space-y-3">
      <StatusBanner title="Identity evidence does not calculate effective access" tone="info">
        <p>
          Effective decision remains unknown. Matching direct records and observed paths do not evaluate
          inheritance, separate share ACLs, conditions, privileges or restricted-token semantics.
        </p>
      </StatusBanner>
      {value.truncated ||
      value.assessments_truncated ||
      value.principals_truncated ||
      value.entries_truncated ? (
        <StatusBanner tone="warning" title="Resource explanation is bounded or partial">
          <p>
            Some assessments, principals, records or analysis states were omitted. Missing records cannot
            establish an absence.
          </p>
        </StatusBanner>
      ) : null}
      <p className="text-xs">
        Observed ACL principals: {value.observed_acl_principals}; visited edges: {value.visited_edges};
        analysis states: {value.analysis_states}.
      </p>
      {value.bindings.length ? (
        <details className="access-evidence-provenance-disclosure">
          <summary>Exact recorded identity matches ({value.bindings.length})</summary>
          <ul className="mt-2 space-y-3 text-xs">
            {value.bindings.map((binding) => (
              <li key={`${binding.principal_id}:${binding.identity_key}`}>
                <strong>Principal record {binding.principal_id}</strong>
                <code className={codeClass}>{binding.identity_key}</code>
                <code className={codeClass}>{binding.native_id}</code>
                <p>
                  Basis: {humanizeEvidenceValue(binding.basis)}.{" "}
                  {binding.direct_subject_identity
                    ? "Direct stable-identity match."
                    : `Historical paths: ${binding.path_indices.map((index) => index + 1).join(", ")}.`}
                </p>
                {binding.display_name ? <p>Display label: {binding.display_name}</p> : null}
              </li>
            ))}
          </ul>
        </details>
      ) : (
        <p className="text-xs">
          No exact observed principal binding was returned. Names are never used as identity matches.
        </p>
      )}
      <h5 className="text-sm font-semibold">Matching stored permission records</h5>
      {value.direct_entries.length ? (
        <div
          aria-label="Matching stored permission records"
          className="min-w-0 overflow-x-auto"
          role="region"
          tabIndex={0}
        >
          <table className="min-w-[36rem] text-left text-xs [&_td]:px-2 [&_td]:py-3 [&_td]:align-top [&_th]:whitespace-nowrap [&_th]:px-2 [&_th]:py-2">
            <caption className="sr-only">
              Historical direct entries; no effective-access decision
            </caption>
            <thead>
              <tr>
                <th>Record IDs</th>
                <th>Stored effect</th>
                <th>Normalized rights</th>
                <th>Inheritance / expiry</th>
              </tr>
            </thead>
            <tbody>
              {value.direct_entries.map((entry) => (
                <tr key={entry.id}>
                  <td>
                    Entry {entry.id}
                    <br />
                    Assessment {entry.assessment_id}
                    <br />
                    Principal {entry.principal_id}
                    <details>
                      <summary>Evidence keys</summary>
                      <code className={codeClass}>{entry.entry_key}</code>
                      <code className={codeClass}>{entry.evidence_hash || "Hash not recorded"}</code>
                    </details>
                  </td>
                  <td>
                    {humanizeEvidenceValue(entry.entry_effect)}
                    <small className="block">{humanizeEvidenceValue(entry.entry_kind)}</small>
                  </td>
                  <td>
                    {entry.normalized_rights.length
                      ? entry.normalized_rights.join(", ")
                      : "Not recorded"}
                    {entry.rights_truncated ? (
                      <strong className="block">Rights projection is partial</strong>
                    ) : null}
                  </td>
                  <td>
                    {humanizeEvidenceValue(entry.inherited_state)}
                    <small className="block">Expires: {timestamp(entry.expiration_at)}</small>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <StatePanel
          title="No matching direct records returned"
          description="This bounded retained evidence does not show matching entries. It does not prove that no permissions exist or that access is denied."
        />
      )}
      <h5 className="text-sm font-semibold">Observed membership paths</h5>
      <IdentityPathsView paths={value.paths} />
      <IdentityLimitations items={value.limitations} />
    </div>
  );
}

export function IdentityEdgesView({ value }: { value: IdentityEdgePage }) {
  return value.items.length ? (
    <ul aria-label="Stored direct membership edges" className="space-y-3">
      {value.items.map((edge) => (
        <li
          className="min-w-0 rounded border border-slate-300 p-3 text-xs dark:border-slate-700"
          key={edge.edge_key}
        >
          <strong>{humanizeEvidenceValue(edge.semantics)}</strong>
          <p className="mt-1">Member key</p>
          <code className={codeClass}>{edge.member_key}</code>
          <p className="mt-1">Parent key</p>
          <code className={codeClass}>{edge.parent_key}</code>
          <details className="mt-2">
            <summary>Edge key and token flags</summary>
            <code className={codeClass}>{edge.edge_key}</code>
            <p>
              Enabled:{" "}
              {edge.attributes.enabled === undefined ? "not recorded" : String(edge.attributes.enabled)};
              deny-only:{" "}
              {edge.attributes.deny_only === undefined
                ? "not recorded"
                : String(edge.attributes.deny_only)}
              .
            </p>
          </details>
        </li>
      ))}
    </ul>
  ) : (
    <StatePanel
      title="No direct edge returned on this page"
      description="Direct edges and transitive paths are different views. This is not evidence of current nonmembership or denied access."
    />
  );
}
