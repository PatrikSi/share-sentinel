# Deployment and operations

## Support boundary

The checked-in Compose stack is the supported reference topology for a single-host, initial deployment. It pulls application images from GitHub Container Registry (GHCR), can sit behind a separately managed TLS reverse proxy, and is not a turnkey HA design, Kubernetes manifest, or unattended internet-facing appliance.

`docker-compose.dev.yml` is the separate local-development override. It builds API, worker, UI, and collector images from the checkout while preserving the production service topology. Both modes build the database and gateway locally from digest-pinned official bases. Redis uses a pinned official image directly. Application deployments should select one exact release or commit tag across all four GHCR packages; the publication workflows verify their revision and refuse to replace an existing exact tag with a different runnable image.

## Prerequisites

- Docker Engine with BuildKit and Compose v2, the matching checkout and access to the pinned base images and Alpine package mirror
- enough durable disk for Postgres plus retained raw artifacts
- a TLS-terminating reverse proxy for any non-local deployment
- backups for Postgres and the artifact volume

The API and worker must mount the same durable POSIX artifact volume at the same path. Local or ephemeral per-container filesystems are not interchangeable with shared storage.

## Local deployment

Generate a complete local environment and start source-built services:

```bash
./bootstrap.sh
docker compose up -d --build
docker compose ps
./scripts/smoke-routes.sh http://localhost
export SHARE_SENTINEL_SMOKE_PASSWORD='<the SEED_ADMIN_PASSWORD value>'
./scripts/smoke-ingest.sh http://localhost admin@example.com
./scripts/smoke-sharepoint-ingest.sh http://localhost admin@example.com
unset SHARE_SENTINEL_SMOKE_PASSWORD
```

The script creates `.env` with random database, JWT, token-pepper, and administrator secrets, validates the rendered Compose configuration, prints the initial administrator password and exact start command, and sets `COMPOSE_FILE=docker-compose.yml:docker-compose.dev.yml`. The gateway listens on `127.0.0.1:80`; the `bootstrap` service applies migrations and creates the initial admin before the API and worker start.

To regenerate intentionally, pass `--force`. Do not use `--force` on an environment whose generated secrets are already protecting persistent data.

## Production configuration contract

Do not change `APP_ENV` to `production` until HTTPS is in place. Secure browser cookies will not work over plain HTTP.

At minimum, set:

```dotenv
COMPOSE_FILE=docker-compose.yml
APP_ENV=production
APP_HOST=sentinel.example.com
SHARE_SENTINEL_IMAGE_TAG=v2.0.0
GATEWAY_BIND_ADDRESS=127.0.0.1
GATEWAY_HTTP_PORT=8080
AUTH_COOKIE_SECURE=true
TRUSTED_HOSTS=sentinel.example.com
CORS_ORIGINS=https://sentinel.example.com
TRUSTED_PROXY_CIDRS=172.16.0.0/12,192.0.2.10/32
POSTGRES_PASSWORD=<unique-random-secret>
JWT_SECRET=<at-least-32-random-characters>
TOKEN_PEPPER=<different-at-least-32-character-secret>
SEED_ADMIN_EMAIL=<initial-admin-address>
SEED_ADMIN_PASSWORD=<strong-unique-password>
```

The bootstrap script can create this contract without placing secrets in shell history:

```bash
./bootstrap.sh \
  --production sentinel.example.com \
  --admin-email admin@example.com \
  --image-tag v2.0.0
```

It defaults to `latest` when `--image-tag` is omitted. Use an exact `vX.Y.Z` or `sha-<full-commit>` tag for a repeatable production rollout. If the GHCR packages are private, authenticate the deployment host with a read-only package token before pulling:

```bash
docker login ghcr.io
```

GitHub controls package visibility separately from repository visibility. Maintainers publishing a public deployment should mark all four `share-sentinel-*` packages public in the repository package settings; otherwise every deployment host must authenticate before `docker compose pull --ignore-buildable`.

`APP_HOST` is the single hostname accepted by the bundled Traefik routers. It must be one canonical DNS-name/IPv4-style value without a scheme, port, path, empty label, or rule metacharacter; both the hardening check and gateway health check fail otherwise. `TRUSTED_HOSTS` is the API-level host allowlist. The deployed `APP_HOST` must also appear in `TRUSTED_HOSTS`; the latter may contain additional names only when another trusted ingress normalizes them to `APP_HOST` before the bundled gateway. Direct `localhost` or `127.0.0.1` access is not an implicit production alias—set `APP_HOST` to the exact name used by local automation. Keeping one gateway host also keeps Traefik's request-host-keyed in-flight limits to one pool.

`TRUSTED_PROXY_CIDRS` must cover the API's immediate Traefik peer and every trusted proxy hop represented in `X-Forwarded-For`. Do not add client networks or broad public ranges. If the chain is incomplete, audit and rate-limit attribution stops at the first untrusted proxy rather than trusting spoofable headers.

### Optional OpenID Connect login

OIDC is disabled by default. Register a confidential web client at one trusted provider, register the callback URI exactly, and add the following after HTTPS is working:

```dotenv
OIDC_ENABLED=true
OIDC_DISPLAY_NAME=Company SSO
OIDC_ISSUER=https://id.example.com/tenant
OIDC_AUTHORIZATION_ENDPOINT=https://id.example.com/authorize
OIDC_TOKEN_ENDPOINT=https://id.example.com/token
OIDC_JWKS_URI=https://id.example.com/keys
OIDC_CLIENT_ID=share-sentinel
OIDC_CLIENT_SECRET=<protected-high-entropy-client-secret>
OIDC_CLIENT_AUTH_METHOD=client_secret_basic
OIDC_REDIRECT_URI=https://sentinel.example.com/api/auth/oidc/callback
OIDC_SCOPES=openid profile email
OIDC_EMAIL_CLAIM=email
OIDC_ALLOWED_EMAIL_DOMAINS=example.com
OIDC_REQUIRE_EMAIL_VERIFIED=true
OIDC_AUTO_PROVISION=false
OIDC_ALLOW_EMAIL_LINKING=false
OIDC_START_RATE_LIMIT=300
OIDC_START_RATE_WINDOW_SECONDS=60
OIDC_CALLBACK_RATE_LIMIT=1200
OIDC_CALLBACK_RATE_WINDOW_SECONDS=60
OIDC_CALLBACK_CORRELATION_RATE_LIMIT=5
OIDC_CALLBACK_CORRELATION_RATE_WINDOW_SECONDS=60
OIDC_TOKEN_EXCHANGE_MAX_CONCURRENT=8
OIDC_TOKEN_FAILURE_BACKOFF_SECONDS=5
```

Use the exact issuer and endpoints documented by the provider; this release intentionally does not perform discovery or follow HTTP redirects. Both `openid` and `email` are mandatory scopes. `OIDC_REDIRECT_URI` must share the browser application's origin, use the configured `API_ROOT_PATH`, and end at the exact `/auth/oidc/callback` route without a query. The reference topology therefore uses `https://<APP_HOST>/api/auth/oidc/callback` and serves the UI and API from the same gateway origin. Split-origin UI/API OIDC deployments are intentionally rejected. Production configuration rejects non-HTTPS or malformed OIDC URLs. State is short-lived and one-time in Redis, while issuer/subject bindings are durable in Postgres. Back up both according to their existing roles, and keep Redis available because OIDC start/callback fail closed when state cannot be verified.

The start and callback ceilings are broad per-client-IP safeguards sized for corporate NATs; a lower browser-correlation limit is applied only after valid one-time state is consumed. Tune them from observed login volume without removing the two layers. Token exchange also has a non-blocking per-API-replica bulkhead and a short provider-failure backoff so an IdP outage cannot occupy the entire synchronous request pool. Monitor `share_sentinel_oidc_token_exchanges_total` and `share_sentinel_oidc_token_exchanges_inflight`; repeated `busy`, `backoff`, or `failed` outcomes indicate IdP latency, insufficient API replicas, or an unsafe limit.

Start with both `OIDC_AUTO_PROVISION=false` and `OIDC_ALLOW_EMAIL_LINKING=false`. A sysadmin can open a user in **Settings → Users** and pre-bind the exact immutable provider `sub`; this creates a durable issuer/subject binding without trusting an email match. The UI sends the displayed issuer as an optimistic precondition, so a provider change while the page is open is rejected instead of binding the subject in the wrong namespace. Binding and unlinking require typed email confirmation and are audited. Another sysadmin must perform an unlink for your own account, and unlinking revokes the target user's current local sessions.

Automatic email linking is an explicit compatibility option. When `OIDC_ALLOW_EMAIL_LINKING=true`, the standard signed `email` claim must have `email_verified=true` and `OIDC_ALLOWED_EMAIL_DOMAINS` is mandatory. The allowlist accepts canonical DNS domain names separated by commas (for example, `example.com,corp.example.com`), without schemes, ports, paths, wildcards, or whitespace. Arbitrary claims such as `preferred_username` are not accepted as verified email keys. The same allowlist requirement applies to auto-provisioning; new users are approved non-sysadmins with no project memberships. Once an exact issuer/subject binding exists, login resolves that immutable binding before applying mutable email/domain policy, so an IdP email-claim change does not silently replace or lock out the durable identity. Email policy remains mandatory whenever no binding exists and an automatic path is requested.

ID tokens should include `kid` during normal key rotation. If it is omitted, Share Sentinel accepts the token only when the JWKS contains exactly one algorithm/use/key-operations-compatible verification key; zero or multiple candidates fail closed with an actionable login error.

Keep `OIDC_REQUIRE_EMAIL_VERIFIED=true` in all deployments. If a trusted provider omits `email_verified`, leave both automatic paths disabled and pre-bind exact provider subjects. An existing issuer/subject binding resolves independently of mutable `email` and `email_verified` claims; verification remains mandatory for every automatic linking or provisioning path.

The identity provider remains responsible for MFA, Conditional Access, upstream session policy, and account recovery. Share Sentinel issues its own local refresh session after OIDC succeeds, so disabling an IdP session alone does not revoke an already issued Share Sentinel session. Disable/unapprove the local user or use logout-all when immediate local revocation is required. Protect `.env` and the rendered container environment because the reference Compose topology supplies the client secret there.

Terminate TLS in a separately managed proxy and forward the public hostname to the loopback gateway port. Configure that proxy to:

- accept only the intended hostname
- redirect HTTP to HTTPS
- preserve the `Host` header
- set or append standard `X-Forwarded-For` and `X-Forwarded-Proto` headers
- enforce request and idle timeouts appropriate for large uploads
- add HSTS after HTTPS is confirmed stable

The bundled gateway loads [`deploy/traefik/routes.yml`](../deploy/traefik/routes.yml) through Traefik's file provider and has no Docker-socket access. Static `api:8000` and `ui:3000` upstreams resolve only on the Compose `edge` network. `control` and `data` are internal networks for Redis and Postgres traffic; do not attach the gateway or UI to them.

The bind-mounted public `deploy/traefik` subtree must be readable by the gateway after its capabilities are dropped. Preserve traversable directory permissions and readable route files (for example, `0755` for directories and `0644` for files); a checkout extracted under `umask 077` can otherwise leave a `0700` directory owned by a different user. If gateway health is green but every route returns `404`, inspect the gateway file-provider error and this subtree's ownership/modes. Keep deployment secrets and environment files private; do not recursively relax the whole checkout or restore gateway capabilities. The `edge` network uses the shipping bridge semantics for loopback port publication; making every network internal can prevent that published port from appearing.

Traefik buffers request bodies and returns `413 Request Entity Too Large` before an upstream parses them. The exact `POST /api/projects/{project}/runs/{run}/artifact` route has a dedicated large-body router; `GATEWAY_MAX_REQUEST_BODY_BYTES` defaults to `UPLOAD_MAX_BYTES`. Every other API route uses `GATEWAY_DEFAULT_MAX_REQUEST_BODY_BYTES`, which defaults to 2 MiB so login, settings, and workflow JSON cannot consume the artifact allowance. Static UI routes have a separate `GATEWAY_UI_MAX_REQUEST_BODY_BYTES` ceiling (64 KiB by default). Artifact, ordinary API, and UI traffic also use separate finite in-flight pools configured by their corresponding `GATEWAY_MAX_CONCURRENT_*` setting, with admission running before buffering. The hardening check requires `0 < UI <= default API <= artifact <= API upload limit` and finite pool sizes.

Because buffering happens before application authentication, the artifact router first applies a gateway-local in-flight limit. `GATEWAY_MAX_CONCURRENT_ARTIFACT_UPLOADS` defaults to `2` (allowed `1`–`32`) and wraps the buffering middleware, bounding a single gateway replica's request-spool exposure to approximately `slots × artifact limit` plus overhead. Size the dedicated `gateway_spool` volume and outer ingress policy for that worst case, not for one average upload. This protects capacity but does not prevent an unauthenticated client from occupying the bounded slots; keep the gateway loopback-bound behind an authenticated/rate-limited TLS ingress where denial-of-service exposure matters. Multiple gateway replicas multiply both the slot count and required spool capacity.

Traefik's upstream default stops reading a request after 60 seconds, which is incompatible with the supported large-artifact route. The reference stack therefore sets a finite `GATEWAY_REQUEST_READ_TIMEOUT_SECONDS=14400`, aligned with the browser-facing four-hour maximum request budget, and bounds ordinary non-artifact requests separately with `GATEWAY_MAX_CONCURRENT_DEFAULT_API_REQUESTS=128`. Tune both from measured upload throughput and API latency. Any outer proxy must allow the same end-to-end upload duration while retaining equal or tighter body-size and concurrency controls.

Large accepted artifacts use `gateway_spool`, and multipart compatibility uploads also use `api_spool`, so monitor both and reserve temporary capacity in addition to final artifact capacity. An outer TLS proxy should mirror the route-specific size and concurrency limits. Because the gateway finishes buffering before it forwards an artifact, client response time includes both the client-to-gateway upload and gateway-to-API publication phases; size outer-proxy and collector `--upload-timeout` budgets from the largest tested artifact rather than assuming the collector's 600-second default covers a 10 GiB transfer.

Gateway, bootstrap, API, worker, and collector containers run with read-only root filesystems, all Linux capabilities dropped, and privilege escalation disabled; named volumes or bounded tmpfs mounts provide only their required writable paths. Postgres and Redis also use read-only roots and no-new-privileges, but retain the image defaults needed to initialize volume ownership and drop from root to their service accounts. The UI drops all capabilities and disables privilege escalation, but its root filesystem remains writable because the image generates `runtime-config.js` at startup; making it read-only safely requires a future image layout that separates immutable assets from that one generated file.

## Startup and verification

```bash
docker compose config --quiet
./scripts/check-compose-hardening.sh
docker compose pull --ignore-buildable
docker compose build --pull --no-cache db gateway
docker compose up -d --no-build --pull never
docker compose ps
./scripts/smoke-routes.sh https://sentinel.example.com
export SHARE_SENTINEL_SMOKE_PASSWORD='<the SEED_ADMIN_PASSWORD value>'
./scripts/smoke-production.sh https://sentinel.example.com sentinel.example.com '<the SEED_ADMIN_EMAIL value>'
unset SHARE_SENTINEL_SMOKE_PASSWORD
```

The production smoke verifies the public health route, rejection of an unconfigured Host, hidden API docs, UI routing/body limits, secure browser cookies, response headers, and exact configured CORS origin. CI also starts the gateway with small temporary route-specific body limits and proves the artifact route receives its distinct allowance and finite upload admission. The generic ingest smoke creates and removes its own temporary project; a successful run reaches `COMPLETE`, shows three endpoints and three resources across SMB, NFS, and synthetic SharePoint data, and records the synthetic warning under run Issues. The SharePoint smoke imports two collector-shaped snapshots and verifies persisted assessment context plus stable-ID move, rename, and deletion comparison.

Production-style API startup fails fast when secure cookies, proxy CIDRs, hostnames, secrets, or seed-admin settings are missing. Interactive API docs are disabled outside development/test environments.

API and worker Redis operations use bounded connect and response budgets. `REDIS_CONNECT_TIMEOUT_SECONDS` defaults to `3` and `REDIS_SOCKET_TIMEOUT_SECONDS` defaults to `5`. Keep the socket budget above the worker's three-second blocking stream read. Queue handoff timeouts are treated as ambiguous: the upload remains durably `UPLOADED`, and Postgres-backed recovery can discover it without relying on a second client submission.

Rate-limit counter expiry is attached atomically with Redis `EVAL`. The bundled Redis configuration supports this command. If a managed Redis service uses ACLs, allow `EVAL`; otherwise general request rate limiting follows `RATE_LIMIT_FAIL_OPEN` and login throttling falls back to bounded per-process state rather than distributed enforcement.

API, worker, and worker-health Postgres connection attempts have a five-second default budget. The worker is not startup-gated on Redis and continues its Postgres recovery scan while Redis stream setup is unavailable. API connections default to a 30-second statement and five-second lock budget; worker connections default to a 120-second statement and 15-second lock budget. The `API_DATABASE_*` and `WORKER_DATABASE_*` settings keep these different workloads independently tunable. Size `API_DATABASE_POOL_SIZE + API_DATABASE_MAX_OVERFLOW` across every API replica below the server connection budget.

Inventory CSV exports stream without a fixed row ceiling, but admission is bounded. A renewable Redis lease enforces `API_INVENTORY_EXPORT_MAX_CONCURRENT` (default `4`) globally across all API replicas; do not multiply this number by the replica count when budgeting Postgres queries and outbound bandwidth. `API_INVENTORY_EXPORT_LEASE_SECONDS` (default `300`) controls lease duration and the API renews the lease during a stream. Lease acquisition and renewal fail closed independently of `RATE_LIMIT_FAIL_OPEN`: unavailable capacity admission returns `503` with `Retry-After`, while renewal loss after headers have been sent terminates the response as an incomplete download and records a failed terminal audit. Clients should discard incomplete CSV downloads and retry. Separately, Redis permits `API_INVENTORY_EXPORT_RATE_LIMIT` starts (default `12`) per actor/client identity in each `API_INVENTORY_EXPORT_RATE_WINDOW_SECONDS` window (default `60`); rate exhaustion returns `429` with `Retry-After`, and only this general rate-limit path follows `RATE_LIMIT_FAIL_OPEN`.

Project-shared inventory investigations are also bounded operational state. `API_SAVED_INVESTIGATIONS_MAX_PER_PROJECT` defaults to `200` and is enforced under a project-scoped database advisory lock, so concurrent API replicas cannot race past it. Definition structure and encoded size are capped independently. Raise the limit only after measuring settings-page response size and collaboration needs; a legacy project already above a reduced limit returns its newest bounded window and must delete entries before creating more.

Synchronous item-path comparison is capped by `API_RUN_DIFF_MAX_ITEMS` (default `250000` total items across both runs). Above that envelope the API returns `422` instead of risking unbounded process memory. Large recurring comparisons use the materialized worker workflow. `API_COMPARISON_MAX_ACTIVE_PER_PROJECT` and the worker's `AUTOMATIC_COMPARISON_MAX_ACTIVE_PER_PROJECT` both default to `3` and share a serialized project admission lane; keep them aligned unless measured manual and automatic workload policy requires otherwise. Comparison creation/retry defaults to `12` starts per actor/project in a `60` second window. Resource and per-item results are batch-written, indexed for investigation, and keyset-paginated. Durable phase/cursor checkpoints and bounded work quanta let a worker recover without deleting completed batches or starving ingest indefinitely; explicit operator retry is the only path that resets a failed result.

`COMPARISON_WORK_QUANTUM_SECONDS` (default `30`, allowed `5`–`300`) and `COMPARISON_WORK_QUANTUM_BATCHES` (default `20`, allowed `1`–`1000`) bound one comparison claim before it yields to Postgres recovery. Raising either value reduces claim overhead but increases latency for other work in a serial worker; tune them only from measured comparison and ingest age.

Finding evaluation is also bounded: `FINDING_EVALUATION_BATCH_SIZE` defaults to `500` (allowed `50`–`5000`) and `FINDING_RESOLUTION_BATCH_SIZE` defaults to `250` (allowed `25`–`1000`). The former controls one policy candidate batch and the latter bounds authoritative resolution/accepted-risk maintenance. Increase either only after measuring statement time, lock pressure, and finding backlog.

Artifact part writes preserve configured free-space headroom under a cross-process POSIX advisory lock. Multi-replica storage must support `flock`, hard links, and directory `fsync`; raw known-length capacity exhaustion returns `507`, while lock/I/O unavailability returns retryable `503`. These checks do not serialize unrelated host writers, so keep reserve thresholds above measured external growth and the maximum concurrent part envelope.

Compose uses bounded local JSON logs (five 20 MiB files per service), a three-minute worker stop budget, and a one-minute API stop budget. Those budgets leave checkpoint/rollback margin beyond the default database statement timeouts; UI, Postgres, and Redis have separate shorter or service-appropriate budgets. Override the logging block when forwarding to a managed log driver, but retain an explicit disk/retention policy.

Compose passes the database password through libpq's `PGPASSWORD` environment input and keeps it out of the URL, so generated or operator-supplied passwords may contain URL-reserved characters without manual percent encoding. Treat the rendered container environment as secret-bearing operational state.

Raw NDJSON ingestion limits each physical record to `INGEST_MAX_RECORD_BYTES` (default 8 MiB, maximum 16 MiB) before allocation. Compact JSON remains capped at 50 MiB by default and 128 MiB maximum; larger inventories must use streaming NDJSON. `INGEST_GZIP_MAX_BYTES` defaults to 10 GiB decompressed so the worker matches the collector and API's default 10 GiB artifact envelope, while the 200x expansion-ratio guard still rejects compressed bombs. Batch size and identity cache settings also have fail-fast upper bounds; see the worker configuration reference for exact ceilings. Oversized artifacts terminalize the run with a validation error, while unsafe worker configuration prevents startup.

The collector independently caps its uncompressed NDJSON spool at 10 GiB with `--max-artifact-bytes`. Keep that value at or below the reviewed API upload and artifact-storage envelope; setting it to `0` disables the collector-side guard and should be an explicit operator decision. File outputs spool beside their destination before atomic replacement, while container stdout and upload-only collection use the persistent `/data` volume. Budget collector storage for the state database plus the final artifact and its in-progress spool.

Compact `.json` and `.json.gz` are SMB/NFS collector compatibility formats; the SharePoint collector accepts only streaming `.ndjson`, `.jsonl`, or their gzip variants so provider metadata is preserved. The bundled SMB/NFS collector caps compact reconstruction at 8 MiB per endpoint and 40 MiB total, while the worker caps compact JSON materialization at 50 MiB by default. Use NDJSON/JSONL for normal and large collections.

The prebuilt UI writes `/runtime-config.js` when its container starts, using `VITE_API_BASE_URL`, `VITE_CSRF_COOKIE_NAME`, and `VITE_CSRF_HEADER_NAME` from Compose. This keeps one published UI image compatible with deployment-specific API paths and CSRF names. Unsafe values fail container startup instead of being injected into JavaScript; keep the VITE CSRF values identical to the corresponding `AUTH_CSRF_*` API values.

## Published images and tags

The workflows build and publish these images:

- `ghcr.io/patriksi/share-sentinel-api` — API runtime plus bootstrap/migrations
- `ghcr.io/patriksi/share-sentinel-worker` — Redis ingest worker
- `ghcr.io/patriksi/share-sentinel-ui` — static UI served by Nginx
- `ghcr.io/patriksi/share-sentinel-collector` — standalone SMB/NFS and SharePoint Online collector CLIs

Verified `main` commits receive an immutable `sha-<full-commit>` tag. The run that still matches the live branch head also advances `latest`; a superseded run deliberately skips that mutable tag. Verified release tags reuse the commit image set and add the exact `vX.Y.Z`; release jobs do not rebuild the SHA set or rewrite `latest`. Before publication, main runs tests, dependency audits, local image scans, local builds, a full ingest smoke, and a production-style security smoke. It then publishes staging candidates, pulls and revision-checks them, scans the registry artifacts, exercises a clean production stack from those candidates, and only then creates the commit tags. Main publication runs share one ordered lane and recheck the live branch head immediately before moving `latest`, so an older run cannot finish after a newer one and roll the tag backward. Existing commit and version tags are never overwritten: a rerun must resolve to the same runnable image identity and revision or fail, and registry inspection errors fail closed rather than being treated as absence. Release verification pulls, scans, and production-smokes the canonical commit set again before promoting `vX.Y.Z`. Final jobs verify every promoted tag resolves to the tested image identity. Published images include OCI source/revision labels, provenance, and an SBOM attestation.

The four component images live in separate registry packages, so promotion of either `latest` or `vX.Y.Z` updates their tags sequentially rather than atomically. CI verifies all four identities after promotion, but an observer could still pull during that short window. Treat one exact `vX.Y.Z` or `sha-<full-commit>` value across all services as the deployable image set; use `latest` only as a development convenience.

## Persistence and backups

Durable state is split across:

- `pgdata`: authoritative users, projects, runs, inventory, tokens, and audit data
- `artifacts`: raw uploaded artifacts required for ingest and retained run data
- `redisdata`: stream and rate-limit state; Postgres-backed recovery can rediscover some queued runs, but Redis should still be treated as operational state
- `collector_output`: optional collector artifacts and SharePoint delta/snapshot state when the `tools` profile is used

`gateway_spool` and `api_spool` contain temporary request data, are not recovery state, and should not be backed up. Monitor their filesystem consumption and clear abandoned data only while the stack is stopped or through a reviewed operational procedure.

Back up Postgres and the artifact volume as one operational recovery point. A database restore without matching artifacts can leave stored run metadata pointing to missing files. Encrypt backups when scan paths and host data are sensitive, and test restoration before relying on it.

SharePoint delta state is an optimization as well as a checkpoint. Losing it does not corrupt server inventory, but the next collection must perform a bounded full Graph enumeration before it can publish a new complete snapshot. Do not share one state file between concurrent assessment identities or tenants. Opaque imported tokens intentionally use token-derived isolation scopes; token rotation retains the old scope and starts a safe full sync, so use a separate disposable state database and a documented rotation/archive policy for that mode.

Before widening a SharePoint rollout, capture per-run item/artifact growth, Graph retry and reset counts, partial-library failures, collector volume headroom, worker ingest age, API/database latency, and Postgres storage growth. A few oversized libraries can dominate the workload; test tenant skew rather than relying only on average library size. Graph throttling should reduce throughput through bounded retries, safety limits should stop collection with an explicit partial result, and the worker queue should absorb only a measured bounded ingest burst—not an unlimited schedule backlog.

Each upload attempt is stored under a new immutable artifact key before Postgres selects it for the run. A process or database failure before that pointer commit can leave an unreferenced file, but it cannot overwrite the previously committed artifact. Run and project deletion, plus cleanup of superseded uploads, remove files on a best-effort basis after the database change. Explicit request cancellation cleans up its in-progress upload, but a process kill or power loss can leave stale files under `.multipart`; failed post-commit deletions can also leave immutable-object orphans. Retention schedules are disabled by default; the optional [operator lifecycle runner](operator-lifecycle.md) adds explicit policy, concrete-plan approval and durable history. Run the documented artifact reconciler in dry-run mode, review missing references and age-bounded candidates, then apply only a bounded batch under the deployment's backup and retention policy.

## Upgrades

The current source pins Traefik 3.8.3, PostgreSQL 19.0, Redis 8.12.2, Python 3.15.3 slim, Node.js 26.15.1 Alpine and Nginx 1.31.11 Alpine by digest. Nginx retains the released mainline channel. Unreleased application changes require a matching source build; previously published tags retain their original code and image set.

**Existing PostgreSQL 16 installations must complete the [PostgreSQL 19 migration runbook](postgresql-19-upgrade.md) before the ordinary upgrade steps below.** Changing the tag or moving directories cannot upgrade a database cluster. The `pgdata` volume now mounts at `/var/lib/postgresql`, and PostgreSQL 19 stores its cluster under `19/docker`. Upstream startup detects old root data and refuses to initialize over it. Keep the old volume and artifact backup for rollback; never use `docker compose down -v` during an upgrade.

Redis 7.4 to 8.12 also requires a persistence backup and rollback plan. Stop API, worker, bootstrap, and external collectors before stopping Redis cleanly, and retain an offline copy of its entire `/data` volume, including the multipart AOF directory/manifest and any RDB. Rehearse on a copy before upgrading the live volume. Once Redis 8 writes persistence, rollback uses the retained Redis 7 copy with the old checkout; do not assume Redis 7 can read files rewritten by Redis 8. Quiesce writes before switching, and account for queued jobs and pending stream entries. Redis 8 offers RSALv2, SSPLv1, or AGPLv3 licensing; the earlier RSALv2/SSPLv1 options remain available. Record the deployment/distribution's applicable choice rather than treating the image as BSD-licensed. See [Redis licensing](https://redis.io/legal/licenses/).

The local PostgreSQL 19 build switches to the Debian `setpriv` utility in both startup scripts and removes the vulnerable Go helper. It keeps the data layout, locale provider and UID/GID 999. A 19.0 to 19.0 update requires no major-version migration. The gateway build updates the signed Alpine packages while retaining the Traefik binary. These builds are local to the deployment host. Only the four application images are published to GHCR.

Keep the exact inspected image IDs and retain the images for rollback. The `-local1` tags are mutable and a fresh build can select newer Alpine fixes. For scheduled cold backups, set the reviewed PostgreSQL image ID in [the operator policy](operator-lifecycle.md#cold-backup-prerequisites), review the new plan and retain the previous image and policy for older backups. Use `--no-build --pull never` on restarts to avoid replacing a reviewed image. See [the image audit](dependency-maintenance.md#scheduled-advisory-evidence) for remaining distribution advisories.

Production bootstrap normalizes accepted DNS hostnames to lowercase. UI runtime API settings require a same-origin path and reject protocol-relative URLs.

1. Read `CHANGELOG.md` for migrations, environment changes, and caveats.
2. Back up Postgres, Redis persistence, artifacts, and deployment configuration. Complete the major-version migration above when upgrading an existing PostgreSQL 16 installation.
3. Pull or check out the intended tag.
4. Set `SHARE_SENTINEL_IMAGE_TAG` to the intended exact release tag.
5. Run `docker compose config --quiet`, `docker compose pull --ignore-buildable` and `docker compose build --pull --no-cache db gateway`. Review the resulting images.
6. Run `docker compose up -d --no-build --pull never` and watch the one-shot `bootstrap` service.
7. Confirm all long-running services are healthy, run the route smoke test, and verify a synthetic ingest.

Alembic migrations are applied forward by bootstrap. Monitoring upgrade `0014` creates source, finding, occurrence, and item-history state while staging foreign keys for existing large tables; `0015` validates those constraints and creates query indexes concurrently outside a transaction. Audit migration `0016` adds nullable retained-attribution columns and the new-row trigger; `0017` creates its lookup indexes concurrently; restart-safe `0018` installs idempotent parent triggers and backfills live-parent legacy rows in committed ID-ordered batches of at most 5,000. Migration `0019` creates the small external-identity binding table and does not enable OIDC by itself. Migration `0020` builds concurrent indexes for every run-retention cascade/reference path and must complete before retention is applied on populated data. Migration `0021` adds nullable saved-investigation trust/version/encoded-size metadata without expanding legacy JSONB during DDL. Small uncompressed legacy definitions are admitted only through conservative database-size checks plus bounded application validation and are promoted when safely rewritten; compressed, large, or invalid legacy definitions remain visibly unavailable until an operator replaces or deletes them. Back up first, pause user/token/project rename and deletion until `0018` completes, and test the full chain against production-sized data. A legacy row receives its parent's label at upgrade time, not a historical label that may already have changed; an already orphaned parent cannot be reconstructed. If bootstrap is interrupted, resolve the underlying failure and rerun it—the concurrent-index and trigger steps are recovery-safe. Automated downgrade or zero-downtime multi-version compatibility is not promised in the current release line.

The Unreleased source adds `0022_notifications`, `0023_policy_configuration`, `0024_maintenance_jobs`, concurrent `0025_inventory_search_index` and `0026_identity_snapshots`. Back up first and deploy matching API/worker/UI builds through ordinary bootstrap. Review [notification opt-ins](notifications.md), [policy provenance](project-policy-settings.md), [operator approvals/recovery](operator-lifecycle.md) and [identity schema/provider permissions](identity-snapshots.md); applying tables alone does not configure outbound delivery, schedules or provider collection.

## Capacity and scaling limits

- One worker process handles one job at a time. Multiple replicas use database claims and per-run advisory locks, but should be added only with shared artifact storage and measured database/Redis headroom.
- Run-diff detail arrays are bounded and disclose truncation; comparisons above the synchronous item envelope are rejected. The materialized path handles recurring large comparisons, but retained resource/item history grows with every completed pair and needs an explicit retention/capacity policy.
- The default 10 GiB ceiling is enforced both by Traefik before forwarding and by the API while it streams into artifact storage. Traefik must buffer accepted bodies, while multipart compatibility uploads are subsequently pre-spooled by the HTTP framework; first-party clients use raw request bodies to avoid the second spool. Size `gateway_spool`, `api_spool`, and artifact storage for the intended upload concurrency, and configure every external proxy with an equal or lower ceiling.
- The Compose deployment has single Postgres, Redis, and gateway instances and therefore no HA guarantee.
- The API metrics endpoint exposes durable run/comparison ages, Redis retained/pending/lag state, source/finding posture, artifact headroom, and per-component collection success. It is not a full tracing system or per-record worker-stage dashboard.
- Inventory collections use stable keyset order but do not yet expose arbitrary server-side column sorting; the UI intentionally avoids page-local sorting that would misrepresent the full result set.

Use [Operations, scale, and recovery](./operations.md) for the reference workload, capacity smoke, diagnostics, alerts, and failure playbooks. Capacity testing and a deployment-specific recovery plan remain required before treating the current release as a critical production service.
