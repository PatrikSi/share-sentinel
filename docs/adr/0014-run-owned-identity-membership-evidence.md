# ADR 0014: Keep identity and membership snapshots as run-owned historical evidence

- Status: Accepted
- Date: 2026-12-20
- Scope: approved improvement programme E5; collection/storage and bounded read integration

## Context

Direct permission entries can name groups, while the existing evidence model deliberately avoids inferring membership from names or incomplete provider responses. The approved E5 capability adds explicit provider snapshots and conservative explanations. It must preserve the separate evidence planes in [ADR 0008](0008-effective-access-evidence-boundary.md) and the credential/cloud boundaries in [ADR 0011](0011-collector-trust-boundaries.md).

This decision extends ADR 0011's deferral for collecting and inspecting membership evidence. It does not relax the prerequisites for effective-access computation or authorize broader provider consent.

## Decision

Use the versioned `identity_membership_v1` artifact contract inside existing schema-2 NDJSON framing. Strict standard-library normalizers are identical in the API, worker and collector build contexts; an executable parity check prevents independent drift. Existing schema-1 inventory and schema-2 direct-permission artifacts remain supported. Identity evidence requires an explicit declared feature and preserves its own run/snapshot envelope.

Store snapshots, nodes and composite-scoped edges under the owning scan run through migration `0026`. The worker shares these writes with physical-line checkpoints, owns canonical identity keys and content digests, accepts exact duplicate replay and rejects conflicts. Run reset/delete removes the evidence. There is no mutable global directory cache or separate identity-retention stream.

Bind identities by provider, issuer, native ID and applicable run/server scope. Labels, login names and email addresses do not participate. Windows local SAM and domain SIDs share syntax, so a SID prefix alone cannot establish domainhood. Imported directory evidence must assert its issuer explicitly. Registry machine GUID, SMB server GUID and host-name fallback identities remain distinct. A local process token cannot bind remote SMB principals.

Retain source collection interval, `as_of`, expiry, source method/version and declared versus consumed coverage. Import does not refresh source clocks. Upload ownership and artifact integrity do not establish the truth of a claimed directory origin: provenance remains a project uploader assertion. Metadata bounds, sensitive-key rejection and URL-shaped-value rejection reduce accidental credential inclusion; they are not exhaustive secret detection.

Graph collection is opt-in for selected group UUIDs, uses GET-only direct-membership pages and bounded breadth-first nesting, and retains the existing selected-cloud origin and run-wide retry budget. Additional delegated membership scope is requested only when the operator explicitly selects identity collection; hidden membership requires an existing explicit grant. App registrations/consent are never changed by the collector. Caller-dependent visibility, hidden members and documented Graph v1.0 omissions preserve partial semantics.

Native Windows export queries only the current process token. It creates a protected exporting-user/SYSTEM DACL atomically, validates the actual opened handle's local volume and persistent ACL support before writing, and cleans rejected empty targets by handle. It does not query remote AD/LDAP/SAM or reconstruct complete Windows token/access semantics. Native Windows acceptance remains a platform gate.

The read integration is project/run scoped and requires both `read:runs` and `read:inventory` with current viewer access. It bounds nodes/edges, graph work, matching permission entries and response bytes. Detailed reads are audited and recheck current credentials, role, artifact identity and snapshot/consumer epoch before release. Cursors bind that scope and filters; evidence responses prohibit HTTP storage.

An observed nonzero-edge path is a historical positive relationship. Expired, partial, cyclic, capped, questionable-clock or unconfirmed-run evidence cannot support complete absence. Even a fresh reported-complete selected scope yields only `not_observed`, never a current `not_member` or access denial. Resource explanations expose exact join bases, direct entries and unresolved inheritance/share-ACL/token limitations; their effective decision remains unknown. No path, including a deny-only/disabled token SID, upgrades an allow conclusion.

## Consequences

- Analysts can inspect provider-reported relationships alongside existing direct grants without conflating them with IAM or effective access.
- Collection remains optional and explicitly bounded; unavailable permissions preserve inventory and visible incomplete coverage.
- Matching API/worker/collector rollout and retained contract support are required; old workers cannot interpret the new records.
- Team/SLA workflows, application-user synchronization, automatic collector execution, a general directory service and local AI remain outside this decision.
- Linux contract/mocked-provider results do not establish live Graph, native Windows, WAM, SMB or production recovery acceptance. Record those gates separately.

[Operator, artifact and integration details](../identity-snapshots.md).
