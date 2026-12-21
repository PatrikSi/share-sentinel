# Testing and Validation

## Automated tests

Backend tests include:

- auth and security helpers
- request context and dependency resolution
- token scope logic
- admin safety guards
- settings router coverage
- user all-project assignment coverage
- source registration, failed/disabled observations, freshness, and automatic-baseline idempotency
- finding deduplication, reopen/authoritative resolution, accepted-risk expiry, revision conflicts, and per-finding bulk audit
- durable comparison retry/recovery plus item add, remove, move, ambiguity, permission-change, and cursor-resume behavior
- bounded effective-access evidence and unknown-on-incomplete semantics

Collector tests include authentication identity parsing, read-only SMB capability evidence, DFS/NFS truthfulness, national-cloud endpoint isolation, certificate safety, bounded Graph retries/paging, governance-field compatibility fallbacks, and state upgrades. UI tests cover monitoring payload normalization, structured error propagation, bounded fetches, and finding-assignment behavior; typechecking and a production build remain required even when unit tests pass.

Run Linux component suites with Python 3.15 and UI checks with Node.js 26 LTS. Use the complete runtime/development hash locks rather than resolving a new transitive tree. Native Windows CI has Python 3.14 as supported and 3.15 as a candidate; installing/importing the broker wheel does not establish live WAM behavior. See [dependency maintenance](../dependency-maintenance.md) for the support decision.

From the repository root, an API-only environment can run the ordinary component suite (repeat with the worker or collector lock in a separate environment):

```bash
python -m venv .venv-api
.venv-api/bin/python -m pip install --require-hashes -r api/requirements-build.lock
.venv-api/bin/python -m pip install --require-hashes --no-build-isolation -r api/requirements-dev-linux-py315.lock
(cd api && ../.venv-api/bin/ruff check . && ../.venv-api/bin/python -m pytest -q -p no:cacheprovider)
(cd ui && npm ci && npm audit --audit-level=high && npm test && npm run build)
.venv-api/bin/ruff check scripts
.venv-api/bin/python scripts/check-release.py
```

Optional native contracts skip without their explicitly supplied disposable services. These skips are not native acceptance. CI keeps the component suites and a separate required PostgreSQL 19/Redis job. That native job runs the complete API/cross-component contracts and fails on skips, collection failures, empty execution or test failures. Successful `main` runs still publish staging candidates, pull/scan exact registry artifacts and verify a production-style stack before immutable commit promotion; tag gates reverify that commit set. Local checks do not imply that remote CI or publication ran.

### Complete native cross-component gate

Use a clean checkout/archive on a non-root POSIX account. The runner refuses an existing or symlinked `api/.env` using metadata only and never modifies it. The fixture environment excludes inherited deployment settings. The filesystem-permission contract deliberately requires non-root execution; its platform skip makes the strict gate fail elsewhere.

In one dedicated Python 3.15 development environment, install the reviewed union of API, worker and collector locks so actual worker/collector round trips have their dependencies. This does not add collector dependencies to the API runtime image:

```bash
python -m venv .venv-contracts
.venv-contracts/bin/python -m pip install --require-hashes -r api/requirements-build.lock
.venv-contracts/bin/python -m pip install --require-hashes --no-build-isolation -r api/requirements-dev-linux-py315.lock
.venv-contracts/bin/python -m pip install --require-hashes --no-build-isolation -r worker/requirements-dev-linux-py315.lock
.venv-contracts/bin/python -m pip install --require-hashes --no-build-isolation -r collector/requirements-dev-linux-py315.lock
.venv-contracts/bin/python -m pip check
.venv-contracts/bin/python scripts/validate-sample.py
```

Set `NATIVE_CONTRACT_DATABASE_URL` only to an approved loopback database named `share_sentinel_test` or `ss_contract_*`; the role must create temporary schemas and `pg_trgm`. Set `NATIVE_CONTRACT_REDIS_URL` only to dedicated loopback Redis. The runner maps all current native test URLs and the locked worker interpreter, then runs:

```bash
.venv-contracts/bin/python scripts/run-native-contracts.py --output /private/new-native-contracts.json
```

The output must be a new file in an existing private directory. Relative output is anchored to the caller's directory. The private, exclusive-create JSON summary contains counts and safe test-file basenames, never raw test parameters, failure messages, SQL, response bodies or credentials. It is capped at 256 KiB/400 file buckets; existing buckets continue accumulating after the cap, and omitted reports are explicit. CI retains only this sanitized summary for seven days. A failed/interrupted run or missing artifact is never a pass.

The native gate includes audit/retention/history migrations, notification delivery, policy configuration, operator maintenance, search contracts, current authorization and ordered revocation, local IdP/stream/error boundaries, two-process Redis/retention recovery and identity ingestion/read contracts. It also explicitly selects the worker's PostgreSQL comparison/claim, Redis pending-message and actual comparison SIGKILL/resume modules; optional component-suite skips cannot hide these native cases. Windows token/ACL tests remain in the separate supported/candidate Windows lanes; Linux mocks do not establish native Windows acceptance.

## Smoke validation

End-to-end smoke checks verify:

- UI project route returns app shell
- UI settings route returns app shell
- API health endpoint returns `ok=true`
- Settings API route is correctly routed (not proxy 404)
- Auth login route is wired to API (not proxy 404)
- A tracked artifact reaches `COMPLETE` through Redis and the worker
- Normalized endpoint, resource, item, and warning counts match the fixture
- Synthetic SharePoint provider IDs, library type, exposure evidence, canonical metadata, and provider filters survive end-to-end ingest
- Two collector-shaped SharePoint snapshots retain assessment context and correlate stable IDs across folder/file moves, renames, and deletion
- Project deletion requires an exact-name confirmation and cleans up its artifact
- Production hides API docs, emits security headers, uses secure cookies, and allows only the configured CORS origin

Run:

```bash
./scripts/smoke-routes.sh http://localhost
export SHARE_SENTINEL_SMOKE_PASSWORD='<the SEED_ADMIN_PASSWORD value>'
./scripts/smoke-ingest.sh http://localhost admin@example.com
./scripts/smoke-sharepoint-ingest.sh http://localhost admin@example.com
unset SHARE_SENTINEL_SMOKE_PASSWORD
```

The SharePoint smoke uploads the tracked full-sync and delta-shaped fixtures into one temporary project, verifies both runs reach `COMPLETE`, checks provider-filtered inventory, and asserts that run comparison reports two moves and one removal without treating the snapshot modes as different assessment perspectives.

Against a production-style deployment, pass both the reachable gateway URL and the configured host router name:

```bash
export SHARE_SENTINEL_SMOKE_PASSWORD='<the SEED_ADMIN_PASSWORD value>'
./scripts/smoke-production.sh https://sentinel.example.com sentinel.example.com admin@example.com
unset SHARE_SENTINEL_SMOKE_PASSWORD
```

Validate the rendered deployment restrictions in both published-image and local-build modes:

```bash
./scripts/check-compose-hardening.sh -f docker-compose.yml
./scripts/check-compose-hardening.sh -f docker-compose.yml -f docker-compose.dev.yml --profile tools
./scripts/check-postgres-storage.sh "$(docker compose -f docker-compose.yml config --format json | jq -er '.services.db.image')"
```

The storage check creates and removes its own disposable volume. It verifies that the pinned PostgreSQL image rejects a legacy root data directory without replacing its markers. Existing deployments must follow the [PostgreSQL 19 migration runbook](../postgresql-19-upgrade.md); this guard is not a migration.

CI additionally starts Traefik with both ingress ceilings set to 1,024 bytes. The production smoke sends a 1,025-byte multipart body to the artifact route and a 1,025-byte JSON body to login; both must return `413` before reaching FastAPI. This also catches accidental routing of ordinary endpoints through the large artifact allowance.

For a larger streaming ingest, generate a synthetic NDJSON artifact and pass it as the optional third argument. The smoke performs a dependency-free bounded structural/count validation before upload, waits for completion, verifies persisted inventory, and removes its temporary project:

```bash
python3 scripts/generate-capacity-artifact.py \
  --output /tmp/share-sentinel-capacity.ndjson.gz \
  --endpoints 10 \
  --shares-per-endpoint 10 \
  --items-per-share 1000
export SHARE_SENTINEL_SMOKE_PASSWORD='<the SEED_ADMIN_PASSWORD value>'
export SHARE_SENTINEL_SMOKE_TIMEOUT_SECONDS=900
./scripts/smoke-ingest.sh http://localhost admin@example.com /tmp/share-sentinel-capacity.ndjson.gz
unset SHARE_SENTINEL_SMOKE_PASSWORD SHARE_SENTINEL_SMOKE_TIMEOUT_SECONDS
```

See [Operations, scale, and recovery](../operations.md) for the workload model, acceptance signals, and failure-injection sequence. Run `./scripts/doctor.sh` for non-mutating route and local Compose diagnostics.

## Coverage history and evidence reports

Coverage/report tests exercise null and partial history, keyset pagination, scope checks, report bounds and escaping, admission/audit failures, and stale UI navigation. CI and release checks also run the real PostgreSQL suite, including repeatable-read consistency under concurrent lifecycle updates, compressed oversized JSON, retention, and exact item pivots:

```bash
cd api
EVIDENCE_HISTORY_TEST_DATABASE_URL='postgresql+psycopg://test_user:test_password@localhost/test_database' \
  pytest -q -p no:cacheprovider tests/test_evidence_history_postgres.py
```

Use a disposable test database whose role can create schemas and `pg_trgm`. The suite creates a unique schema and removes it after execution. With no URL configured, these integration tests skip; the ordinary unit/component suites remain available.

## Dependency audit

Run the pinned tool environment and all supported locked manifests:

```bash
python -m venv .venv-audit
.venv-audit/bin/python -m pip install --require-hashes -r scripts/requirements-tools-linux-py315.lock
.venv-audit/bin/python scripts/dependencies.py check
.venv-audit/bin/python scripts/audit-dependencies.py --output-dir /private/new-python-audits
(cd ui && npm ci && npm audit --audit-level=high)
```

Preserve complete reports and policy-gate failures. A filtered image scan is not an all-stack clearance, and an unavailable published artifact is not a successful rescan. [Maintenance and residual service findings](../dependency-maintenance.md).

## Deployment checks

After API/UI changes:

```bash
docker compose build api worker ui
docker compose up -d api ui gateway
```

Then re-run smoke validation.
