# Release readiness checklist

Use this checklist before publishing a public release of the current tree. It is split between items already present in the repository and maintainer-run checks that should happen for each tagged release.

## 2026-12-22 local follow-up

The [seven local image scans and inventory measurements](engineering/evidence/2026-12-22-remediation.json) supersede the December 21 service-image results for this checkout. Trivy reported no occurrences with a fixed version for the scanned distribution packages. The unfiltered inventory includes one critical libxml2 match in PostgreSQL and other unfixed advisories. See [dependency maintenance](dependency-maintenance.md#scheduled-advisory-evidence) before rollout.

The native API and worker database checks passed 2,481 tests without skips. The UI passed 454 tests, typecheck, production build and static delivery. Chromium, Firefox and WebKit passed the inventory density and keyboard checks on synthetic data. A local cold backup restored 38 tables and one artifact into fresh volumes. A worker resumed one queued run. Earlier latency limits and external acceptance requirements remain open. The [deployment procedure](deployment.md#upgrades) now includes two local service builds and requires retaining the database image for backup recovery.

## 2026-12-21 local implementation assessment (historical)

The December20 programme is implemented in local reviewed increments, with team/SLA features and local AI deferred. The live [implementation ledger](engineering/implementation-2026-12-20.md) distinguishes completed evidence from remaining gates. Source version remains **2.0.0** with new behavior under **Unreleased**; no new release tag, source push or deployment has been performed. The December3 assessment below is historical.

| Requirement | Local evidence / remaining gate |
|---|---|
| Features and maintenance | Durable notifications, revisioned policy settings, operator maintenance/recovery and bounded identity snapshots have independently reviewed implementation and component/native contracts. See the ledger for scope and opt-in configuration. |
| Coherent backend contracts | Complete strict native API plus six worker database/recovery cases: **2,449 passed**, no skips/omitted file reports, Python3.15.3. [Evidence](engineering/evidence/2026-12-21-final-native-contracts.json). |
| Final UI source/build | **448 tests/60 files**, no skips, typecheck/build,191 committed build inputs and46 served application-dist files verified against local image; runtime configuration and actual static delivery pass. [Evidence](engineering/evidence/2026-12-21-ui-boundaries.json). |
| Recovery and feature HTTP workflows | Actual merged-image coldbackup/freshrestore, ordinary-worker interrupted identity/policy resume, session/key expiry, TLS delivery/retry/redrive and policy/conflict/rollback pass on owned synthetic services. [Evidence](engineering/evidence/2026-12-21-merged-backend-recovery.json). Intended-deployment recovery/TLS remains required. |
| Final application browser | All64 real-backend checks pass across Chromium22/Firefox21/WebKit21 on the final immutable UI/API/worker set, with owned cleanup complete. Earlier observation/CSS/PID-limit failures are preserved as harness evidence. [Exact workflows, source and conditions](engineering/evidence/2026-12-21-real-backend-browser.json). This is not native Safari/vendor/TLS-deployment acceptance. |
| Final Compose smoke | Both fresh local projects pass bootstrap, full doctor, routes, generic/SharePoint ingest and production HTTP posture; collector CLI checks pass. All owned resources are removed. [Exact commands and limitations](engineering/evidence/2026-12-21-final-compose-smoke.json). This is not TLS or intended-deployment acceptance. |
| Loading measurements | Final three-image/three-engine cohort completes648rows with no failed/omitted samples. Cold inventory encoded static bytes742447→177195; dashboard filtering4→1 requests. Visible/settled/LCP/interaction regressions remain, and the uniform5percent tail hypothesis is not met. [All measured groups and limits](engineering/evidence/2026-12-21-final-browser-cohort.json). |
| Dependency, source and image checks | Fifteen locked Python audits report no known advisories; exact reviewed raw-Git static/secret gates pass. All four final local application images and Redis pass the fixable HIGH/CRITICAL image gate. Official Traefik3HIGH and PostgreSQL30HIGH/1CRITICAL remain unsuppressed; full inventories retain other findings. [Final image evidence](engineering/evidence/2026-12-21-final-images.json). This is not all-stack clearance. |
| Reporting and native/vendor limits | Private vulnerability reporting was enabled and read back during this programme. Native Windows3.15/live WAM, Graph/AD/SMB/NFS and intended deployment are not certified by Linux/synthetic tests. |
| Remote CI and publication | No CI/publication for these new local commits is claimed. A separately authorised main push must finish the existing CI/publication and exact-SHA-image verification before any release tag. Anonymous GHCR availability and intended package visibility remain unverified. |

## 2026-12-03 candidate assessment

The prepared version is **2.0.0**, because saved-investigation PATCH/DELETE now require an optimistic-concurrency timestamp and operator privileges. The changelog explains client and database upgrade requirements. This assessment starts at `de2ef0f`; earlier full tests and image scans are recorded in the [image review](reviews/2026-12-03-latest-images.md). A version-only change does not turn earlier evidence into a new full runtime certification.

| Requirement | Status | Evidence / next step |
|---|---|---|
| Application behavior and image compatibility | verified-in-scope | 1,881 tests, isolated migrations, final image gates and smokes at `de2ef0f`; documented upstream limitations remain. |
| Aligned release metadata and client upgrade notes | verified-in-scope | `check-release.py --tag v2.0.0`, wrong-tag rejection, 200 exact Node 26 UI tests and production build, 85 focused collector tests on host Python 3.12, unchanged dependency graph. |
| Source integration into `main` | verified-in-scope | Fetched remote `main` is `8effeb4`, an ancestor of `dev`; a fast-forward is possible. No merge or push was performed during assessment. |
| CI and four SHA images for the final release commit | implemented-unverified | The successful remote CI run covers old main `8effeb4`, not this candidate. After an authorized main push, wait for the full CI/publication workflow and verify all four exact SHA images before tagging. |
| Private security reporting | absent | GitHub read-only API reports `enabled=false`. A maintainer must enable it before marking the public-release checklist item complete. No repository setting was changed. |
| Package visibility and anonymous availability | implemented-unverified | GitHub package metadata returned `403` for missing `read:packages`; manifest inspection with an empty Docker configuration returned `unauthorized` for all four existing `latest` references. Confirm intended visibility/authenticated deployment access before release; no package setting was changed. |
| Remaining public-release exercises | partial | Representative capacity measurements, the checklist's live recovery/conflict exercises, and `doctor.sh` against the latest stack lack current release evidence. No performance/fault campaign was run during this assessment. |
| Intended production deployment and all-stack advisory gate | partial | Upstream Traefik/PostgreSQL/Redis advisories remain; intended-deployment restore, migration, TLS and sizing acceptance remain required. These are not Git fast-forward failures. |

Pushing `main` is publication-capable: successful CI automatically publishes verified commit images and advances `latest`. Pushing `v*` additionally promotes versioned images and publishes GitHub release archives/checksums. Do not push both refs together; the exact main commit must finish its required gates before a release tag is pushed. Existing deployments should use exact image tags and the PostgreSQL 19 migration runbook.

## Already present in the current tree

- [x] Top-level project documentation: `README.md`, `docs/README.md`, and subsystem READMEs
- [x] Contributor and governance docs: `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SUPPORT.md`, `SECURITY.md`, and `LICENSE`
- [x] Architecture and workflow docs covering API, UI, settings, and ingest behavior
- [x] Cookie-backed browser sessions with CSRF protection and session invalidation on logout and password resets
- [x] Project-scoped API tokens with hashed storage, scoped authorization, and expiry defaults
- [x] Worker retry scheduling, stale-run recovery, and Docker health checks backed by heartbeat files
- [x] Durable collection-source registration, compatible automatic baselines, time-sliced comparison recovery, item-level history, and an evidence-backed findings lifecycle
- [x] Bounded and recursively redacted audit metadata with per-finding bulk accountability and audited sensitive evidence reads
- [x] Artifact headroom/deep-write health plus dry-run-first, bounded reconciliation of missing references, stale multipart files, and orphan candidates
- [x] Automated tests for API, worker, and collector components
- [x] Local Docker Compose deployment with bootstrap, API, worker, UI, Postgres, Redis, and gateway services
- [x] CI with dependency audits, Linux and Windows SharePoint collector tests, UI production build, production/development Compose validation, all four application image builds, live generic and SharePoint diff ingests, and a production-style security smoke test
- [x] GHCR publication for main-branch `latest`, exact commit, and exact release image tags with high/critical vulnerability scans, provenance, and SBOM attestations
- [x] Tracked synthetic ingest fixtures for mixed-provider inventory and SharePoint full-to-delta comparison
- [x] Tag-driven source archives and SHA-256 checksums

## Per-release validation

- [ ] Pick the release commit and tag name
- [ ] Confirm the release commit completed main CI and all four `sha-<full-commit>` images exist before pushing the tag
- [ ] Run `./bootstrap.sh` and `docker compose up -d --build` from a clean checkout
- [ ] Run `./scripts/smoke-routes.sh http://localhost`
- [ ] Run `./scripts/doctor.sh --url http://localhost` and resolve every failure
- [ ] Run `./scripts/smoke-ingest.sh http://localhost` with `SHARE_SENTINEL_SMOKE_PASSWORD` set
- [ ] Run `./scripts/smoke-sharepoint-ingest.sh http://localhost` with `SHARE_SENTINEL_SMOKE_PASSWORD` set
- [ ] Run `./scripts/check-compose-hardening.sh` for both base and development Compose configurations
- [ ] Generate and ingest a representative streaming capacity artifact using `scripts/generate-capacity-artifact.py`; record host sizing, ingest rate, API latency, and worker memory
- [ ] Run API tests from the source checkout: `cd api && pip install -r requirements-dev.txt && pytest -q -p no:cacheprovider` (bootstrap/tooling tests also need the repository files outside `api/`)
- [ ] Run worker tests: `cd worker && pip install -r requirements-dev.txt && pytest -q`
- [ ] Run collector tests: `cd collector && pip install -r requirements-dev.txt && pytest -q`
- [ ] Run UI validation: `cd ui && npm ci && npm run typecheck && npm run build`
- [ ] Exercise a recurring source through two compatible complete runs; verify automatic comparison, item-history rows, finding deduplication, and source freshness/coverage in the UI
- [ ] Interrupt a materialized comparison after at least one committed batch; verify recovery resumes its durable cursor and publishes no partial result before `COMPLETE`
- [ ] Exercise finding revision conflict, accepted-risk expiry/reopen, assignment, and atomic page-bulk behavior; inspect both occurrence and audit activity
- [ ] Run `python scripts/check-release.py --tag vX.Y.Z`
- [ ] Run Python and npm dependency audits
- [ ] Run `./scripts/smoke-production.sh` against the production-style hostname and gateway

## Security and deployment checks

- [ ] Replace all default secrets in `.env`
- [ ] Keep `ALLOW_NEVER_EXPIRING_API_TOKENS=false` unless you have a reviewed exception for a non-production environment
- [ ] Set `APP_ENV=production`-style values, `AUTH_COOKIE_SECURE=true`, and a TLS-terminating reverse proxy before internet exposure
- [ ] Set `TRUSTED_HOSTS` and narrow `CORS_ORIGINS` and `TRUSTED_PROXY_CIDRS` to the real deployment topology
- [ ] Verify deep health is reachable only by sysadmins and metrics only by a sysadmin session or the dedicated monitoring scrape token
- [ ] Confirm the artifact volume is durable and shared consistently between API and worker
- [ ] Verify backup restore, worker interruption/recovery, and storage-headroom alerts on the intended production topology
- [ ] Review audit logs after smoke testing to confirm auth, upload, and ingest events are recorded as expected
- [ ] Review finding/source/comparison/effective-access/artifact-reconciliation events and confirm metadata is bounded and contains no collector secrets
- [ ] On an upgraded PostgreSQL copy, verify the bounded audit-attribution backfill completes; confirm post-trigger events retain IDs and event-time labels after user/token/project rename or deletion, and confirm legacy live-parent rows are explicitly interpreted with upgrade-time labels
- [ ] Confirm the non-skipped `audit-attribution-postgres` workflow job passed for the release commit and tag
- [ ] Set documented retention and backup policies for raw artifacts, normalized inventory, item history, findings/occurrences, comparisons, and audit records
- [ ] Confirm SharePoint authority/Graph/SharePoint hosts match the selected cloud and that certificate files meet the collector's ownership/mode checks

## Open source release checks

- [ ] Confirm the repository host has a private security reporting path enabled
- [ ] Draft release notes in `CHANGELOG.md`, including user-visible behavior changes, migrations, and new env vars
- [ ] Push the matching `vX.Y.Z` tag and verify the release workflow publishes source archives and checksums
- [ ] Confirm all four `vX.Y.Z` GHCR images map to the same tagged source release and commit
- [ ] Confirm all four GHCR packages have the intended visibility; public packages support anonymous Compose pulls
- [ ] Confirm issue tracker, default branch, and support expectations match `SUPPORT.md`
- [ ] Re-read `README.md` and `SECURITY.md` for any placeholders or environment-specific wording before publishing
