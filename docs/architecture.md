# Architecture overview

Share Sentinel is a small multi-process system built around one durable workflow: receive a collection artifact, normalize it into project-scoped inventory, and expose that inventory through a browser UI and automation-friendly API.

## Scope

In scope:

- authentication and authorization
- project and membership management
- run creation and artifact upload
- asynchronous ingest into normalized tables
- inventory review, normalized permission evidence, recurring-source health, findings lifecycle, materialized resource/item history, search, saved investigations, and audit

Out of scope:

- live endpoint collection from the server side
- object storage orchestration
- application-native MFA, OIDC discovery/session federation, or SCIM
- high-availability orchestration beyond the local Docker deployment

## Runtime components

### Gateway

Traefik fronts the API and UI in the default Docker deployment. The bundled Compose file binds it to `127.0.0.1:80` by default.

Traefik loads a checked-in file-provider route to `api:8000` and `ui:3000`; it does not inspect Docker or mount the host socket. The gateway and application processes use restricted container profiles, while separate edge, control, and data networks reduce unnecessary lateral connectivity.

### API

The FastAPI service is the control plane. It owns:

- user auth and browser session cookies
- API token issuance and revocation
- sysadmin settings and audit APIs
- project, membership, run, inventory, source, finding, access-evidence, and comparison APIs
- artifact upload validation and queue handoff

### Worker

The worker consumes `ingest_jobs` from Redis Streams, reads uploaded artifacts from shared storage, writes normalized inventory and permission evidence into Postgres, registers recurring collection sources, evaluates built-in findings, and materializes asynchronous resource and item comparisons. Postgres recovery scans make the queue a delivery accelerator rather than the authority for accepted work. Artifact storage/integrity/framing, comparison SQL batches, and durable recovery/stream helpers have explicit internal module boundaries; `main.py` retains configuration, transaction sequencing and job orchestration. See [ADR 0015](adr/0015-worker-processing-boundaries.md) for ownership, compatibility and recovery verification.

### Postgres

Postgres stores the durable application state:

- users and memberships
- API tokens and refresh tokens
- runs and ingest progress
- endpoints, resources, items, and ingest errors
- normalized permission assessments, principals, and entries
- credential-free collection sources and their freshness/coverage state
- findings, immutable occurrences, and analyst lifecycle state
- materialized run-comparison state plus resource- and item-change rows
- audit events
- saved investigations

### Redis

Redis is used for:

- ingest queueing through Streams
- login throttling and fixed-window rate limiting
- short-lived, one-time OIDC authorization state when OIDC login is enabled

### Shared artifact storage

The default deployment uses a shared `/artifacts` volume mounted into the API and worker. The API writes immutable raw uploads there; the worker reads from the same location during ingest. Readiness enforces configured capacity headroom, and deep health verifies a bounded write/fsync/rename cycle.

This is a hard deployment invariant: both services must share the same durable filesystem path, not just similar local directories.

### UI

The React UI is a browser client for the API. It does not talk directly to Postgres, Redis, or the worker.

Inventory and run browsing use separate typed query/collection controllers and presentation modules. Route pages retain saved-view/export or lifecycle/comparison admission, and every server request still performs authorization. Collection state is bounded and scoped to the current actor, authentication generation and project/run/query; it cannot grant access. See [UI processing boundaries](ui-performance-and-caching.md#inventory-and-run-processing-boundaries) and the [reviewed source/evidence](engineering/evidence/2026-12-21-ui-boundaries.json).

### Collector

The bundled collector is an external producer. It can write a compatible artifact locally or create a run and upload the artifact directly to the API.

## Data flow

### 1. Collection

The infrastructure collector scans SMB and NFS targets and writes schema-v1 NDJSON by default, optionally gzip-compressed based on the output suffix. NDJSON records are spooled incrementally so one endpoint tree does not need to be rebuilt in memory; after collection finishes, the finalized artifact is streamed from disk during upload. Explicit `.json` and `.json.gz` outputs remain available as bounded compact-format compatibility exports.

For SMB, each resource keeps a compatibility `access_level` plus independent observed-capability evidence. Directory listing provides list evidence; bounded handle opens request narrow rights for file reading, file/directory creation, existing-file modification, deletion, ACL changes, and ownership changes. The collector always uses `FILE_OPEN` against existing objects and closes the handle without performing the requested mutation. Authorization denials, transient/inconclusive failures, and untested capabilities remain distinct. NFS export discovery does not imply mount or content access and is therefore recorded as unknown.

SMB capability metadata also carries a bounded assessment summary, reason,
share-presence state, and finalized/degraded/transport flags. This keeps
connected-but-not-listable, write-only, unavailable, disabled, no-sample, and
session-loss outcomes intelligible without expanding the legacy database enum.

The SharePoint Online collector is a separate Microsoft Graph workflow with application and delegated assessment perspectives. It maps sites to endpoints, document libraries to resources, and drive items to items while retaining stable provider IDs separately from names and paths. It never requests document content. A local SQLite state database stores metadata snapshots and opaque per-library delta links; tokens are never stored there.

Graph delta pages are staged before publication. Each successful run materializes the complete current library snapshot, including unchanged rows from local state, and advances both the item state and delta checkpoint only after the artifact is durable and any requested upload is accepted. Failed or truncated libraries retain their previous checkpoint and are reported as partial rather than silently appearing complete. This keeps run-to-run inventory semantics consistent while reducing steady-state Graph traffic.

### 2. Upload

An operator or the collector creates a run, uploads the artifact, and the API:

- validates content type, filename, and basic payload structure
- streams the raw artifact to a unique immutable key on shared storage without holding a database transaction for the body transfer
- runs short-lived database phases outside the async event loop, reacquires the run mutation lock, rechecks authoritative status, and records artifact metadata on the run
- enqueues the run id into Redis

### 3. Ingest

The worker consumes the queued job, opens the artifact, parses the records, and upserts:

- endpoints
- resources
- items, including optional size, allocation, timestamp, and file-attribute metadata
- permission assessments, principals, entries, integrity hashes, and bounded evidence summaries when schema-v2 evidence is present
- ingest errors

The worker updates `scan_runs.summary` and `scan_runs.ingest_progress` as it goes. At completion it adds a versioned, consumer-owned active-inventory aggregate to the run summary. Repeated dashboard and extension-facet reads therefore scale with selected run count rather than retained item count; active or legacy runs use only a bounded fallback and expose coverage when an exact aggregate is unavailable. This is an online materialization: upgrades do not rewrite the item table, and the normal database recovery pass repairs older completed runs incrementally. Once a run is complete, the worker also derives a stable source from credential-free collection context. A disabled source still accepts inventory, but does not claim new automatic comparison or policy work; a bounded unit already claimed before the switch may finish and remains visible in coverage/audit state.

Saved investigation JSON is a separate trust boundary. New validated writes persist a schema marker and compact encoded size; floating-point values are excluded so JSONB numeric canonicalization cannot invalidate that marker. For upgrade compatibility, list reads project an unmarked legacy value only when PostgreSQL reports no column compression and a conservative binary size cap admits it, after which the normal structural/encoded validator runs. Compressed, large, or invalid legacy rows remain visible with an unavailable reason and can be deleted or replaced without ORM-loading their definition. A safe legacy definition is promoted when an operator updates it. Optimistic `updated_at` tokens prevent concurrent operators from silently overwriting or deleting one another's shared views.

If Redis queue handoff falls back, the run can remain `UPLOADED` until the worker discovers it through its recovery scan.

Permission entries are normalized under consumer-owned identity keys and written in bounded set-based batches. The final reconciliation verifies persisted cardinality, derives comparison hashes from stored rows, and removes unsupported negative conclusions.

### 4. Monitoring and findings

An enabled recurring source searches the newest 20 earlier complete runs for an equivalent provider, target, assessment identity, collection mode, and comparison contract. The worker creates one idempotent automatic comparison for the selected baseline/current pair. No compatible candidate is recorded as unavailable/degraded coverage; a first run therefore does not pretend it was compared. Source freshness is an operator expectation, not a server-side schedule.

Versioned built-in policies consume explicit positive run evidence and materialized comparison rows. A finding has one stable deduplication identity, immutable occurrences, and mutable assignment/status/risk-expiry state. State findings are cleared only by an authoritative replacement observation; incomplete scans preserve the previous finding. Analyst and system transitions are audit events.

### 5. Materialized comparison

For large histories, the API stores an idempotent queued comparison instead of loading both inventories into an HTTP process. The worker validates run state and collection compatibility, derives tenant/provider-aware resource and item identities, and inserts changed or indeterminate rows in bounded batches. Results and progress checkpoints commit together; recoverable work resumes from Postgres and remains hidden from readers until complete.

Provider item IDs can support move and rename classification. Path-derived identities support bounded add/remove and metadata history but cannot prove a move. Incompatible structural, content, identity, or permission evidence produces explicit limitations or indeterminate rows.

### 6. Query and review

The UI and API clients query Postgres-backed endpoints for:

- project inventory
- run detail and issues
- source health and coverage
- findings queue, occurrences, assignment, risk expiry, and analyst activity
- run-to-run diff
- paginated resource/item comparisons and before/after evidence
- bounded direct/observed/computed access explanations
- audit history
- user and token administration

## Trust boundaries

The most important boundaries are:

### Browser and public HTTP boundary

User-controlled requests hit the API through a static, file-configured gateway with no Docker-socket access. The gateway enforces the configured request-body ceiling before forwarding; browser auth then uses cookies and CSRF checks for unsafe methods. The `edge` network contains the gateway, UI, and API, while internal `control` and `data` networks isolate Redis and Postgres traffic.

### Artifact ingestion boundary

Uploaded artifacts are treated as untrusted input. The API validates upload shape and the worker applies decompression and parser limits before normalization.

### Admin control boundary

Sysadmin routes can manage users, memberships, tokens, and global audit data. This is the highest-privilege application surface.

### Automation boundary

Project API tokens are separate from browser sessions and are scoped by role and explicit token scopes.

### Shared storage boundary

Artifacts live outside the database on a shared volume. Both the API and worker must be trusted to access that storage path.

## Authentication and authorization model

Share Sentinel splits auth into two paths:

### Browser sessions

- short-lived JWT access cookies
- refresh cookies
- CSRF cookie/header checks for unsafe methods
- session invalidation on logout, logout-all, password change, admin password reset, disable, and unapprove
- optional OIDC authorization-code login with PKCE and nonce, followed by the same local access/refresh session issuance
- durable identity binding by the configured issuer and provider subject; email is used only for an explicitly configured initial link or auto-provision decision

### API tokens

- stored hashed in Postgres
- project-scoped
- constrained by membership role plus token scopes
- intended for collector and automation use cases

Authorization is project-scoped for most operational workflows and sysadmin-scoped for global settings and governance routes.

## Failure and recovery model

The worker is designed for asynchronous ingest and partial recovery:

- runs can be resumed from saved ingest progress
- stale pending Redis messages are reclaimed
- `UPLOADED` runs can be rediscovered if queue handoff falls back
- worker replicas claim different recoverable rows and use a per-run advisory lock as a final duplicate-execution guard
- dependency failures retry with capped jitter while poison data terminates only the affected run

Current caveats:

- retryable ingest failures are rescheduled with bounded backoff before the run is marked `FAILED`
- Redis stream loss or unavailability does not remove the durable `UPLOADED` state; the worker periodically discovers due runs from Postgres
- automatic monitoring never stores collector credentials and does not infer a source when normalized collection context is unavailable
- partial or failed collection cannot auto-resolve a state finding; expired risk acceptance is reopened by bounded worker maintenance and audited
- comparison APIs reject reads until terminal completion, so a recovered job cannot expose an internally consistent-looking partial result
- NDJSON records and compact JSON compatibility documents have explicit parser/materialization limits; large collections should use NDJSON
- the default deployment uses a worker heartbeat file and container healthcheck instead of an HTTP health endpoint
- the default Compose deployment is for local operation, not HA orchestration
- inventory views can include data from `INGESTING` runs until ingest settles
- delegated SharePoint discovery is security-trimmed and can be incomplete; its collection context is preserved with the run so it is not confused with an authoritative application inventory
- synchronous diff has an explicit item envelope and bounded detail arrays; larger resource and item histories use the asynchronous materialized workflow

## ADR-style decisions

### ADR 1: Async ingest instead of request-time parsing

Artifacts are parsed by a worker, not inline with the upload request. This keeps uploads responsive and allows progress tracking and recovery.

### ADR 2: Project-scoped RBAC plus separate sysadmin control plane

Operational review stays inside project roles, while global user, token, and audit administration is restricted to sysadmins.

### ADR 3: Cookie-backed browser sessions plus project API tokens

Interactive browser use and automation use different credential types. This keeps browser CSRF handling separate from automation token scoping.

### ADR 4: Shared artifact volume instead of object storage in the default stack

The bundled deployment favors a simpler local-first topology. Raw artifacts are written to a shared volume so the API and worker can coordinate without introducing external object storage as a required dependency.

### ADR 5: Evidence dimensions instead of one access verdict

Provider permission records, bounded capability observations, exposure evidence, coverage, and effective-access computation are different claims. They are stored and presented separately; a missing or denied observation cannot be promoted into a negative permission conclusion.

### ADR 6: Materialized resource comparison with explicit indeterminacy

Large comparisons run in the worker and persist paginated resource results. Appearance or disappearance is definitive only under equivalent authoritative structural scope. Unmatched resources or suspected changes from incompatible collection planes are marked indeterminate rather than silently treated as change.

Further decisions are recorded as standalone ADRs:

- [ADR 0007: continuous monitoring and findings](./adr/0007-continuous-monitoring-and-findings.md)
- [ADR 0008: effective-access evidence boundary](./adr/0008-effective-access-evidence-boundary.md)
- [ADR 0009: durable item history](./adr/0009-durable-item-history.md)
- [ADR 0010: artifact storage operating contract](./adr/0010-artifact-storage-operating-contract.md)
- [ADR 0011: collector trust boundaries](./adr/0011-collector-trust-boundaries.md)
- [ADR 0012: durable audit attribution](./adr/0012-durable-audit-attribution.md)
