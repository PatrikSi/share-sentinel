# share-sentinel

[![CI](https://github.com/PatrikSi/share-sentinel/actions/workflows/ci.yml/badge.svg)](https://github.com/PatrikSi/share-sentinel/actions/workflows/ci.yml)

Share Sentinel is a self-hostable workspace for ingesting SMB, NFS, and SharePoint Online collection artifacts, tracking project-scoped inventory, monitoring recurring sources, and turning evidence-backed changes into an analyst findings workflow.

The current source includes normalized permission evidence, recurring-source monitoring, findings and durable resource/item history, optional OpenID Connect (OIDC), durable project notifications, revisioned policy settings, operator maintenance/recovery and bounded identity membership snapshots. The additions under **Unreleased** require a matching source build; previously published tags retain their documented behavior. Application-native MFA, SCIM, HA operation and turnkey internet-facing deployment remain outside the support boundary.

It is built around one repeatable loop:

1. collect data with the bundled collector or another compatible producer
2. upload the artifact into a project
3. let the worker ingest it into Postgres
4. review source health, findings, inventory, and durable resource or item history in the UI

## What is included

- `api/` FastAPI control plane for auth, RBAC, projects, runs, inventory, settings, and audit
- `worker/` background ingestion worker fed by Redis Streams
- `ui/` React + Vite single-page app
- `collector/` Python CLIs for SMB/NFS and Microsoft Graph-based SharePoint Online collection, plus optional direct upload
- `docker-compose.yml` for a GHCR-backed single-host stack and `docker-compose.dev.yml` for local source builds

## Quick start

For an existing PostgreSQL 16 installation, complete the [PostgreSQL 19 migration and rollback procedure](./docs/postgresql-19-upgrade.md) before starting this revision. The quick start below creates a fresh deployment.

1. Generate a development environment with random secrets:

```bash
./bootstrap.sh
```

The script creates a mode-`600` `.env`, validates the rendered Compose stack, prints the one-time seed administrator password and exact start command, and refuses to overwrite an existing file unless `--force` is supplied. You can choose the initial login through environment overrides:

```bash
ADMIN_EMAIL=you@example.com ADMIN_PASSWORD='use-a-long-unique-password' ./bootstrap.sh
```

2. Build the application images from the current checkout and start the stack:

```bash
docker compose up -d --build
```

The generated development environment selects both Compose files automatically through `COMPOSE_FILE`.

3. Open the app and sign in with the generated administrator credentials:

- `http://localhost`

4. Optional local routing smoke test:

```bash
./scripts/smoke-routes.sh http://localhost
```

To verify the complete project, upload, worker-ingest, result, and cleanup lifecycle without real infrastructure data, provide the seeded admin password and run:

```bash
export SHARE_SENTINEL_SMOKE_PASSWORD='<the SEED_ADMIN_PASSWORD value>'
./scripts/smoke-ingest.sh http://localhost admin@example.com
./scripts/smoke-sharepoint-ingest.sh http://localhost admin@example.com
unset SHARE_SENTINEL_SMOKE_PASSWORD
```

The tracked mixed-provider fixture is available at [`examples/sample-artifact.json`](./examples/sample-artifact.json). The SharePoint smoke uses a full/delta-shaped fixture pair to validate assessment context, stable-ID move and rename handling, normalized permission ingestion, and a materialized resource comparison end to end.

The bundled Compose file keeps the gateway on `127.0.0.1:80` by default. That is intentional. If you expose the stack on a real network, put it behind TLS and review [SECURITY.md](./SECURITY.md) first.

The base Compose stack pulls versioned application images from `ghcr.io/patriksi`. The development override builds them locally. Both modes build PostgreSQL and Traefik from the pinned Dockerfiles under `deploy/`. See the [deployment guide](./docs/deployment.md#upgrades) for the build and backup steps. Neither topology is a turnkey internet-facing appliance. Use the production bootstrap mode, exact release image tags, TLS, backups, and the deployment guide before network exposure.

The gateway uses a checked-in static Traefik route and never mounts the host Docker socket. It gives only the exact artifact-upload route the `UPLOAD_MAX_BYTES` allowance, applies a much smaller default ceiling to every other API route, bounds both ordinary requests and artifact buffering before the API is reached, uses an explicit long-upload read deadline, and keeps its temporary request spool on a dedicated volume.

## Main workflows

### Dashboard

The dashboard stays project-scoped. It surfaces recent runs, project inventory totals, and shortcuts into inventory, import, and run review.

Every project also has stable `Overview`, `Findings`, `Inventory`, `Changes`, and `Sources` workspaces. Filters and cursors are URL-backed so an investigation can be resumed or handed to another authorized analyst.

### Findings and sources

Complete recurring collections are registered as credential-free sources from normalized provider, target-scope, collection-mode, and assessed-identity context. Sources expose freshness and coverage without storing collector secrets or scheduling collectors from the server.

Enabled sources can compare a new complete run with the newest compatible baseline. Versioned built-in policies create deduplicated findings for explicit SharePoint exposure, observed SMB write capabilities, definitive resource changes, permission-evidence changes, and indeterminate coverage. Analysts can acknowledge, resolve, assign, or accept risk until a required expiry; every occurrence and lifecycle action remains separately reviewable. Partial or failed scans never clear an earlier state finding.

### Notifications and policy settings

Project administrators can configure approved webhook or email destinations, inspect delivery/dead-letter history, rotate signing secrets and explicitly redrive failed deliveries. Notifications persist with the finding/source transition and retry separately; queued work is not reported as delivered. Outbound delivery is off by default and requires an operator-configured destination policy, independent encryption key and optional dispatcher profile. See [notifications](./docs/notifications.md).

Project policy settings allow bounded enablement, severity and threshold changes for built-in policies, with revision conflicts, retained-evidence preview and history/rollback. Each run/comparison keeps the immutable policy snapshot that produced its findings; a rollback creates a new revision. Viewers retain read access, while changes require an administrator session. See [policy settings](./docs/project-policy-settings.md).

### Import

Operators and admins can drop or select multiple JSON, NDJSON, JSONL, or gzip-compressed artifacts to start uploading automatically. Each file creates its own run named after the filename. The upload queue shows per-file progress, cancellation, safe retries, and links to follow ingest without interrupting the remaining uploads.

### Inventory

Project inventory supports three working views:

- `Files & Folders`
- `Resources`
- `Sites & Endpoints`

The page supports guided filters, file/directory shortcuts, an optional query DSL, run scoping, numbered cursor pages, filtered streaming CSV export without a fixed row ceiling, copyable SMB/NFS connection paths, canonical SharePoint links, project-shared saved investigations, and a drill-in evidence panel. The panel deliberately separates provider-declared permissions from collection-time capability observations, coverage, limitations, failures, and assessed identity. SMB results distinguish observed listing, file-read, create-file, create-directory, modify, delete, ACL-change, and ownership-change capabilities instead of treating every listable share as equally readable.

SharePoint results retain stable site, library, and drive-item identities alongside display paths. Provider, resource type, exposure, collection perspective, and deleted-item filters make scheduled application inventories distinguishable from delegated user quick checks. A delegated `USER_VISIBLE` result means visible to the assessed identity; it does not mean public or anonymous.

Optional identity evidence adds stable provider/issuer identities, historical nested membership paths and matching direct permission records to Access evidence. Collect selected Entra groups or import explicit Windows directory/token snapshots under the [versioned identity contract](./docs/identity-snapshots.md). Names do not establish identity, uploaded origin is not independently verified, local process tokens are not remote SMB tokens, and observed group paths never compute a current allow/deny decision. Stale, partial and missing evidence remains explicit.

### Run explorer

Each run is split into five focused tabs:

- `Overview`
- `Diagnostics`
- `Diff`
- `Explore`
- `Search`

Run-scoped saved searches remain browser-local. Project-wide shared investigations live on the project inventory page.

The Diff tab can start a server-materialized comparison between any two recent complete runs. The comparison workspace reports resources that appeared, disappeared, or changed, separates structural, access, and content interpretations, and marks absence as indeterminate when tenant, identity, scope, or collection coverage is not comparable. Resource and item results are processed asynchronously and paginated. Stable provider item IDs distinguish additions, removals, moves, renames, metadata changes, and comparable permission-evidence changes; path-only identities remain explicitly bounded.

Source collection history puts retained run coverage, inventory counts, and diagnostics in chronological context. Select comparison runs there, inspect resource and item field differences, and download finding or comparison evidence as JSON or printable HTML. Count declines remain observations until comparable evidence supports a conclusion. [Coverage history and evidence reports](./docs/coverage-history-and-evidence-reports.md) explains retention limits, report scope, and the workflow.

### Settings

Sysadmins get five settings areas:

- `General` for security posture, token hygiene, and recent audit activity
- `Users` for approvals, password resets, and project memberships
- `Projects` for project ownership, rename, membership review, and guarded deletion
- `API Tokens` for global machine credential administration
- `Audit Log` for global event review and export

### Operator maintenance and recovery

A separate local operator command manages reviewed retention/reconciliation schedules, durable plan/run history, alerts and coordinated PostgreSQL/artifact/Redis backup plus fresh-target restore validation. Schedules are disabled by default; destructive work and cold backups require explicit policy and approval of the concrete plan. Docker administration stays in the operator environment, outside the API/worker. See the [operator lifecycle guide](./docs/operator-lifecycle.md) for admission, recovery and source-resume steps.

## Architecture at a glance

- The API stores uploaded artifacts on the shared `/artifacts` volume.
- The API enqueues ingest work into the `ingest_jobs` Redis stream.
- The worker reads the artifact from the same shared storage and writes normalized inventory and permission evidence into Postgres.
- The same worker registers recurring sources, evaluates built-in findings, and materializes asynchronous resource and item comparisons with durable progress.
- The UI reads only through the API.
- The bootstrap container applies Alembic migrations and seeds the initial admin account.

For a fuller component and trust-boundary walkthrough, see [docs/architecture.md](./docs/architecture.md).

## Security and deployment notes

- Browser auth uses cookie-backed JWT sessions with CSRF protection. Deployments can optionally delegate sign-in to one explicitly configured OIDC provider; the provider remains responsible for MFA and Conditional Access.
- API automation uses hashed, project-scoped API tokens with role and scope checks.
- `GET /api/healthz` and the generic dependency readiness route `/api/healthz/ready` are public for load balancers. Deep health requires a sysadmin session; Prometheus metrics accept either a sysadmin session or the dedicated high-entropy scrape token generated by `bootstrap.sh`.
- The bundled gateway uses static API/UI upstreams and has no Docker-socket access. Compose project networks keep separate deployments from discovering one another.
- Edge, control, and data networks limit direct service connectivity; the API is the only application service attached to all three.
- Traefik applies ingress body ceilings before FastAPI parses requests. The exact artifact route inherits `UPLOAD_MAX_BYTES`; every other API route defaults to 2 MiB, and explicit overrides must remain positive and ordered below the API limit.
- OpenAPI and Swagger docs are intended for development-style environments and are hidden in production-style `APP_ENV` values.
- The default Docker deployment is local-first, not internet-ready. Replace secrets, enable TLS, and review the reverse-proxy posture before exposing it.

See the [deployment guide](./docs/deployment.md) for the production configuration contract, backups, upgrades, and known topology limits.

## Release and support policy

- Source is released from this repository and is the primary supported distribution format.
- Verified API, worker, UI, and collector images are published under `ghcr.io/patriksi/share-sentinel-*`.
- Every verified `main` commit publishes an immutable `sha-<full-commit>` tag. The run still matching the branch head also advances `latest`; superseded runs deliberately skip that mutable tag.
- Matching `vX.Y.Z` tags reuse the already verified `sha-<full-commit>` image set, publish `vX.Y.Z`, and add source archives and checksums.
- When tagged releases exist, expect support to focus on `main` plus the latest tagged release unless a future policy says otherwise.
- Production deployments should select an exact `vX.Y.Z` or `sha-<full-commit>` tag instead of tracking `latest`.

`latest` is a convenience pointer updated by verified `main` builds. The workflows treat existing `sha-<full-commit>` and `vX.Y.Z` tags as immutable and refuse to replace them with a different runnable image. Because the four components are separate packages, registry tag updates are sequential rather than atomic; use one exact tag across all services as the deployment unit for repeatable or production rollouts.

## Current limitations

- Ingest is asynchronous. Runs can stay in `UPLOADED` or `INGESTING` while the worker is catching up.
- Retryable ingest failures are rescheduled with backoff, but terminal parser or data-shape failures still land the run in `FAILED`.
- OIDC SSO is opt-in and supports one statically configured provider per deployment. Share Sentinel does not provide application-native MFA, OIDC discovery, SCIM, or centralized session revocation from an identity provider.
- SMB capability checks are bounded observations made with the scan identity, not a guarantee for every object or for future writes. They request rights on existing handles without creating or modifying content; quotas, read-only storage, security products, and object-specific ACLs can still affect a later operation.
- NFS collection discovers advertised exports and performs a bounded NFSv4 NULL RPC reachability probe, but does not mount or enumerate exports. Authentication and content access therefore remain `unknown` unless a richer external artifact supplies evidence.
- DFS evidence is limited to SMB tree-connect capability and `STATUS_PATH_NOT_COVERED` observations. Logical namespace identity is retained, but referral targets are not followed and credentials are never forwarded without an operator-defined trust policy.
- SharePoint Online collection is metadata-only and does not download document content. Application mode supports tenant-wide scheduled inventory; delegated modes are security-trimmed quick checks and are explicitly non-authoritative for tenant completeness.
- SharePoint direct permission collection is opt-in (`library_roots` or `all_items`), GET-only, caller-dependent, and bounded by object, request, entry, and concurrency budgets. It records Graph sharing/permission entries but does not expand groups or compute effective access. Empty or partial responses never become a negative exposure conclusion.
- Optional SMB permission collection records the filesystem security descriptor on the share root. It is distinct from SMB share-level permissions and from the bounded non-mutating capability probes, and it does not expand group membership or compute a user's effective access.
- Effective-access analysis explains direct provider entries and assessed-identity capability observations separately. It remains `unknown` unless complete, provenance-bearing identity, group, inheritance, and provider semantics support a computed result.
- Continuous monitoring provides source health, compatible comparisons, built-in findings and optional durable notifications. It does not run collectors or store collector credentials. Policy configuration is bounded to built-in policies; executable custom policy code is outside scope.
- The bundled topology remains a single-host deployment. Optional operator policy can schedule retention and coordinated backup/recovery checks, with explicit admission and approval; it does not configure an identity provider, schedule collectors or provide high availability. Artifact reconciliation remains bounded and defaults to dry-run.
- Team queues/SLAs and local AI are deferred. Identity snapshots are bounded historical observations and do not establish directory-wide completeness or current effective authorization.
- The project is best treated as actively evolving rather than as a locked compatibility surface.

## Documentation

- [Docs index](./docs/README.md)
- [Architecture overview](./docs/architecture.md)
- [Deployment and operations](./docs/deployment.md)
- [Operations, scale, and recovery](./docs/operations.md)
- [Security review](./docs/security-review.md)
- [API reference](./docs/reference/api.md)
- [Auth and RBAC reference](./docs/reference/auth-rbac.md)
- [Frontend reference](./docs/reference/frontend.md)
- [Release readiness checklist](./docs/release-readiness.md)
- [Settings guide](./docs/pages/settings.md)
- [API service README](./api/README.md)
- [Collector README](./collector/README.md)
- [SharePoint Online collection](./docs/sharepoint.md)
- [Permission evidence and run comparisons](./docs/permission-evidence-and-comparisons.md)
- [Worker README](./worker/README.md)
- [Durable project notifications](./docs/notifications.md)
- [Revisioned project policy settings](./docs/project-policy-settings.md)
- [Identity and membership snapshots](./docs/identity-snapshots.md)
- [Operator maintenance and recovery](./docs/operator-lifecycle.md)
- [Implementation and validation ledger](./docs/engineering/implementation-2026-12-20.md)
- [Security policy](./SECURITY.md)
- [Contributing guide](./CONTRIBUTING.md)
- [Support guide](./SUPPORT.md)
- [Code of conduct](./CODE_OF_CONDUCT.md)
- [Changelog](./CHANGELOG.md)
