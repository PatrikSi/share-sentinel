# API Service

FastAPI service for auth, project management, run lifecycle, artifact upload, and query endpoints.

## Key properties

- JWT access + refresh tokens
- Hashed API tokens (project scoped)
- Project-scoped RBAC (admin/operator/viewer)
- API token scopes + configurable expiry
- Sysadmin user management endpoints (`/users`)
- Optional self-registration with admin approval workflow
- Login lockout protection with Redis + in-memory fallback
- Password policy and self-service password changes
- Optional cookie session support with CSRF protection for unsafe methods
- Request IDs and request logging
- Backward-compatible structured error envelopes with stable codes and request IDs
- Redis-backed fixed-window rate limits (auth + upload)
- Atomic rate-limit counter expiry and bounded Redis connect/read timeouts
- Deep health endpoint for database, Redis, and artifact-storage durability (`/healthz/deep`)
- Async ingestion queueing via Redis Streams
- Trusted-host enforcement and explicit production configuration validation
- Raw streaming artifact uploads with filename-aware JSON/NDJSON/gzip classification
- Off-event-loop, short-lived database phases around long artifact streams
- Bounded keyset collections and matching tenant/run pagination indexes
- Provider-aware SharePoint inventory fields, stable resource/item identities, collection-context reporting, and evidence-based exposure filters
- Recurring collection-source health, comparison history, a revision-safe findings workflow, occurrence/activity history, and bounded assignee lookup
- Evidence-plane-separated effective-access explanations that preserve unknown group, inheritance, and collection states
- Keyset-paginated materialized resource/item history with explicit operator retry and structured incomplete-state errors
- Bounded, recursively redacted audit metadata and sensitive evidence-read events
- Artifact capacity readiness, deep POSIX durability probes, immutable atomic publication, and dry-run-first bounded reconciliation
- Dry-run-first terminal-run retention with mandatory evidence safeguards, per-run locking/auditing, and reference-aware artifact cleanup

## Local run (without Docker)

```bash
pip install -r requirements.txt
alembic upgrade head
uvicorn app.main:app --reload
```

The API only auto-loads `.env` from the current working directory. If your `.env` lives at the repo root, either:

- run the API from the repo root with `alembic -c api/alembic.ini upgrade head` and `uvicorn app.main:app --app-dir api --reload`
- or copy/link `.env` into `api/` before using the commands above

If you also run the worker outside Docker, point both processes at the same `ARTIFACT_STORAGE_PATH` so uploaded artifacts and ingestion reads use the same shared directory.

Password policy is controlled through environment variables:

- `PASSWORD_MIN_LENGTH`
- `PASSWORD_REQUIRE_LOWERCASE`
- `PASSWORD_REQUIRE_UPPERCASE`
- `PASSWORD_REQUIRE_NUMBER`
- `PASSWORD_REQUIRE_SPECIAL`

If `SEED_ADMIN_PASSWORD` is configured and does not match the active policy, startup fails with a configuration error so the container logs point directly at the invalid env values.

Redis dependency calls use `REDIS_CONNECT_TIMEOUT_SECONDS` (default `3`) and `REDIS_SOCKET_TIMEOUT_SECONDS` (default `5`). Upload queue handoff retries remain bounded; if all attempts fail, the run stays `UPLOADED` for worker recovery and the response reports `queued: false`.

Atomic rate-limit expiry uses Redis `EVAL`. The bundled Redis image supports it; a managed Redis ACL must permit `EVAL` or general API rate limits fail according to `RATE_LIMIT_FAIL_OPEN` while login protection uses its bounded process-local fallback.

API Postgres connections have explicit pool and query budgets. Defaults are a pool of `10`, overflow of `20`, a 10-second pool wait, five-second connect, 30-second statement timeout, and five-second lock timeout. Configure them with the `API_DATABASE_*` settings and keep the aggregate pool across all API replicas below the Postgres connection budget.

Inventory dashboard item counts and extension facets consume the versioned aggregate embedded in each completed run summary. That makes the steady-state plan an indexed `scan_runs(project_id, status)` scope plus small JSON summaries; it does not aggregate the retained `items` table. Admission checks summary count and PostgreSQL serialized-text byte length (`octet_length`) before transferring whole JSON (maximum 1,000 runs and 32 MiB per request). Compressed JSONB storage size cannot bypass that serialized-byte guard. Active and legacy runs may use a fallback only while both the run count (25) and producer-reconciled item estimate (100,000) remain bounded, with a second database-side `LIMIT 100001` check and bounded source CTEs so a stale estimate or concurrent ingest cannot bypass the cap. Fallback extension grouping returns at most 2,049 groups (one sentinel above the 2,048 materialization limit); wider cardinality is explicitly incomplete instead of entering API memory. Larger scopes return unavailable coverage while the worker repairs summaries online; select explicit runs or enforce retention rather than raising these safety bounds casually.

Saved-investigation definitions are admitted using trusted schema-version and compact encoded-size metadata written only after request validation. The additive migration deliberately leaves pre-existing rows unmarked. For compatibility, reads project a legacy definition only when PostgreSQL proves the value is uncompressed and at most 16 KiB in binary storage; the normal structural and 32 KiB encoded validator then revalidates it. Compressed, large, or invalid legacy JSON remains quarantined without online expansion. A metadata update promotes a safe legacy definition to trusted metadata, while operators can safely delete or explicitly replace quarantined rows. Floating-point values are rejected because JSONB canonicalizes exponent and negative-zero spellings; saved-view fields use strings, booleans, bounded integers, lists, and objects. Update and delete require the last observed `updated_at` token and return `409 SAVED_INVESTIGATION_STALE` on concurrent change; the UI preserves the local draft and requires an authoritative reload.

Inventory CSV exports are admitted at two levels before streaming. Redis limits each actor/client identity to `API_INVENTORY_EXPORT_RATE_LIMIT` starts per `API_INVENTORY_EXPORT_RATE_WINDOW_SECONDS` (defaults `12` per `60` seconds); that rate-limit failure posture follows `RATE_LIMIT_FAIL_OPEN`. Separately, a renewable Redis lease enforces `API_INVENTORY_EXPORT_MAX_CONCURRENT` (default `4`) across the whole deployment, not per API replica. Do not multiply this capacity by the replica count. `API_INVENTORY_EXPORT_LEASE_SECONDS` (default `300`) controls lease duration; the API renews it while streaming. Capacity acquisition and renewal fail closed independently of `RATE_LIMIT_FAIL_OPEN`: acquisition failure returns `503` with `Retry-After`, and renewal loss terminates an already-started response as an incomplete download and records a failed terminal audit. Size the global limit against Postgres and aggregate egress capacity.

Alembic bootstrap uses separate migration budgets: `MIGRATION_DATABASE_CONNECT_TIMEOUT_SECONDS` defaults to `10` and `MIGRATION_DATABASE_LOCK_TIMEOUT_MS` defaults to `60000`. Migration statements intentionally do not inherit the short API statement timeout because concurrent index builds may legitimately run for a long time after acquiring their locks.

Synchronous run diff is intentionally bounded. `API_RUN_DIFF_MAX_ITEMS` defaults to `250000` total items across both runs; larger comparisons return an actionable `422` instead of risking process exhaustion. Detail arrays default to 500 records each (request maximum 2000), preserve exact aggregate counts, and return explicit truncation metadata.

Asynchronous resource comparisons are admitted separately. `API_COMPARISON_MAX_ACTIVE_PER_PROJECT` defaults to `3`, while `API_COMPARISON_RATE_LIMIT` and `API_COMPARISON_RATE_WINDOW_SECONDS` default to `12` starts per actor/project per `60` seconds. The API persists dimension-specific compatibility and a durable queued row; workers recover the job from Postgres if Redis handoff fails. Result reads are keyset-paginated and support indexed provider, category, and trigram text filters.

Monitoring source and finding endpoints use dedicated project-token scopes. Source configuration requires project admin; finding lifecycle changes require operator or admin; all project members with viewer access can inspect evidence. Finding writes use an optimistic revision to prevent lost analyst decisions, accepted risk requires a future expiry, and bulk requests are atomic within their bounded ID set.

The effective-access endpoint is intentionally explanatory, not a directory entitlement engine. It separates direct provider permission entries, non-mutating observations for the collector's assessed identity, and provider-computed evidence. If membership, inheritance, retrieval, or semantic coverage is incomplete, the API returns limitations and `unknown` instead of synthesizing an allow or denial.

Artifact storage readiness checks configured byte/percentage headroom. Raw uploads with a valid `Content-Length` are rejected before streaming when they exceed the request limit or cannot preserve configured capacity; each part is rechecked under a cross-process POSIX advisory lock. Capacity exhaustion returns `507` and transient storage/lock failures return `503`, both with `Retry-After` and without filesystem details. The deep sysadmin health probe also exercises the create, fsync, no-overwrite publication/rename, directory-fsync, and cleanup behavior used by uploads. Operators can run `python -m app.maintenance.reconcile_artifacts` in dry-run mode to compare database references with the shared filesystem; deletion requires both `--apply` and a bounded `--max-delete`.

Run retention is a separate operator workflow: `python -m app.maintenance.prune_runs` is a read-only dry run unless apply mode receives the exact confirmation phrase, the fresh dry run's `plan_sha256`, and either `--project-id` or the explicit global acknowledgement `--all-projects`. It only considers old `COMPLETE`/`FAILED` runs, preserves newest evidence, current source run/comparison pointers, non-resolved finding evidence, active comparisons, and queued/retrying/evaluating derived-finding work. It caps each invocation and rechecks worker-compatible locks immediately before deletion. Database deletion and its audit event commit one run at a time; each post-commit artifact attempt records its exact outcome after a final indexed surviving-reference check. `SIGINT` and `SIGTERM` produce an interrupted batch audit when the database remains available. Migration `0020_run_retention_indexes` adds restart-safe concurrent indexes across every cascade/set-null path reached by deletion. See the [run-retention runbook](../docs/run-retention.md) before enabling any external schedule.

Provider-backed run diffs correlate items by stable provider identity within a resource. A path change is reported as a move/rename rather than one removal plus one addition. Diff responses also report whether collection perspectives are comparable; callers should treat a missing, partial, differently scoped, cross-tenant, or differently assessed identity context as a semantic warning even when structural differences are still returned.

First-party artifact clients send the file itself as the request body to `POST /projects/{project_id}/runs/{run_id}/artifact` with:

- `Content-Type: application/json` for `.json`
- `Content-Type: application/x-ndjson` for `.ndjson` or `.jsonl`
- `Content-Type: application/gzip` for gzip variants
- `X-Artifact-Filename` set to a basename ending in `.json`, `.json.gz`, `.ndjson`, `.ndjson.gz`, `.jsonl`, or `.jsonl.gz`

The filename header is limited to 255 characters and cannot contain path separators, controls, or leading/trailing whitespace. Multipart file upload remains available for compatibility. The API ends its authentication transaction before reading the body, stores each attempt under an immutable key, then uses short-lived database sessions off the async event loop to recheck authorization/state, acquire the run lock, select the artifact, and record queue outcome. Cancellation waits for each bounded durable database phase to finish, so a committed pointer or required cleanup is not abandoned halfway through.

`UPLOAD_MAX_BYTES`, `UPLOAD_CHUNK_BYTES`, `REDIS_STREAM_RETRIES`, `REDIS_STREAM_MAXLEN`, token lifetimes, and login-throttle counts/windows must be positive. Upload chunks must not exceed the upload limit or 128 MiB. Invalid settings fail application startup instead of silently disabling the relevant control.

Production-style `APP_ENV` values also require secure cookies, explicit `TRUSTED_HOSTS`, and valid `TRUSTED_PROXY_CIDRS`. Interactive API docs are disabled in those environments. See the repository [deployment guide](../docs/deployment.md) before exposing the service.

## Tests

```bash
pip install -r requirements-dev.txt
ruff check .
pytest -q -p no:cacheprovider
```
