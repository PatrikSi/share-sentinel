# Latest released images — 2026-12-03

The requested update targets current stable major releases, with migration guidance. Work started from `5142efc` on `dev`. Existing deployments and their configuration were not used or changed. No images were published and no branch was pushed.

## Selected images

All references include the exact multi-platform index digest, verified to include Linux amd64. New application builds and local execution were tested on Linux amd64; other architectures were not executed. Alpha and release-candidate tags were excluded. Nginx retains the repository's released mainline channel rather than switching to its separate stable branch.

| Component | Previous | Selected | Primary release information |
|---|---|---|---|
| Gateway | Traefik 3.7.20 | **3.8.0** | [Traefik v3 migration notes](https://doc.traefik.io/traefik/v3.8/migrate/v3/) |
| Database | PostgreSQL 16.16 | **19.0** | [PostgreSQL 19](https://www.postgresql.org/docs/19/release-19.html) |
| Queue/cache | Redis 7.4.12 | **8.12.0** | [Redis 8.12 source](https://github.com/redis/redis/tree/8.12.0) |
| Python runtime | 3.11.15 slim | **3.15.2 slim** | [Python release](https://www.python.org/downloads/release/python-3152/) |
| UI build | Node 24.23.0 Alpine | **26.14.0 Alpine** | [Node release lines](https://nodejs.org/en/about/previous-releases) |
| UI runtime | Nginx 1.31.3 Alpine | **1.31.10 Alpine** | [Nginx releases/channels](https://nginx.org/en/download.html) |
| CI scanner | Trivy 0.72.0 | **0.77.0** | [Trivy release](https://github.com/aquasecurity/trivy/releases/tag/v0.77.0) |

The full tag/digest references are in the Dockerfiles, Compose, workflows, and [scan evidence](../engineering/evidence/2026-12-03-latest-images-scans.json).

## Compatibility changes

- PostgreSQL 19 uses `PGDATA=/var/lib/postgresql/19/docker` and a parent mount at `/var/lib/postgresql`. The default named volume remains `pgdata`, so old root-layout data triggers the official entrypoint's explicit refusal rather than an apparently empty replacement database. A new CI/release check verifies refusal and retained markers using its own disposable volume. Existing installations must use the [16 to 19 runbook](../postgresql-19-upgrade.md), which restores into a new volume before bootstrap and retains the old database and matching Redis/artifact backups.
- Python 3.15 needs current native wheels: psycopg/psycopg-binary 3.3.9, Pydantic 2.14.4 (core 2.50.5), orjson 3.13.0, and ijson 3.6.0. A native Python 3.15 binary-only installation of all three component development manifests passed. Build-time pins are pip 26.3, setuptools 84.2.1, and wheel 0.48.0; actual installer packages are uninstalled after dependency installation. Runtime imports, Argon2 hashing, JSON parsing, worker health, and collector commands still pass.
- Linux CI uses Python 3.15. Native Windows collector CI and documentation use Python 3.14: current MSAL broker runtime wheels stop at CPython 3.14. Native Windows/WAM execution was unavailable on this Linux host and remains an explicit validation limit.
- Node 26 exposes native Web Storage that can shadow jsdom during Vitest runs. Test setup now forwards storage to the actual jsdom window and clears it between tests. All 200 tests pass in the exact Node 26.14.0 builder without disabling Node features. See [Node storage documentation](https://nodejs.org/api/globals.html#localstorage).

No new Alembic migration is introduced by this image update. The PostgreSQL major upgrade is still mandatory for existing version-16 data.

## Migration rehearsals and validation

The isolated PostgreSQL 16.16 → 19.0 dump/restore preserved counts and row-content hashes across all 23 public application tables at Alembic head `0021`. Synthetic evidence included Unicode, JSONB, enums, large sizes, permissions, source/finding/comparison history, audit attribution, and saved investigations. Sequence allocation, `pg_trgm`, input validation, and SHA-256 queries passed. The old-layout startup check exited 1 without changing the source `PG_VERSION`. This does not establish production-sized restore time or customer backup integrity.

The isolated Redis 7.4.12 → 8.12.0 rehearsal used the same disposable AOF volume. It preserved stream payloads, groups and pending work, supported claim/ack, retained expiring rate/OIDC-like keys with decreasing TTLs, and preserved new writes through an additional Redis 8 restart. A complete Redis 7 persistence backup was retained first. Redis 7 reading Redis 8-written persistence was not tested; rollback uses that pre-upgrade backup. [Migration evidence](../engineering/evidence/2026-12-03-latest-images-migration.json) records both rehearsals.

Final checks passed:

- **763 API, 415 worker, 503 collector, and 200 UI tests: 1,881 unique passes.** One native Windows WAM test was skipped. Python suites ran in a disposable Python 3.15.2 virtual environment created from the final API image, with all four optional PostgreSQL integration URLs configured against PostgreSQL 19.0. Repeated runs are not counted twice.
- All four application images built; UID/storage, collector CLI, Nginx configuration, UI runtime validation, and legacy database storage guards passed. Linux wheel resolution, lint, sample/NDJSON/release validators, shell syntax, workflow parsing, Compose hardening, and whitespace checks passed. Python and npm dependency audits reported no known vulnerabilities.
- All six long-running services became healthy and bootstrap exited successfully. Route/asset checks, mixed-provider ingest, full/delta SharePoint ingestion, and materialized comparison checks passed on the final images.
- Production-mode checks passed: readiness/health 200, unknown host 404, secure cookies, hidden docs, CORS, distinct artifact/default/UI body ceilings (413), and bounded upload admission (429). These used HTTP localhost and do not certify external TLS.

Commands, log hashes, runtime scope, and the final source fingerprint are in [validation evidence](../engineering/evidence/2026-12-03-latest-images-validation.json). The tested snapshot matches all 328 source/config/test files exactly; fingerprint `8ce0c96e2897703eb3762bc17db124ea205d451f1a10a1cb05390866aa62a9cd` excludes `docs/` and Markdown.

## Image advisory and license limits

Trivy 0.77.0 used database metadata updated at `2026-12-03T13:06:23Z`. Scans used exact exported image archives, without a Docker socket or network during analysis. No findings were suppressed. The gate is `--ignore-unfixed --severity HIGH,CRITICAL --exit-code 1 --scanners vuln`; a separate full scan retains unfixed and lower-severity findings.

| Final image | Gate HIGH / CRITICAL | Full HIGH / CRITICAL | Gate outcome |
|---|---:|---:|---|
| API | 0 / 0 | 53 / 0 | Pass |
| Worker | 0 / 0 | 53 / 0 | Pass |
| Collector | 0 / 0 | 54 / 0 | Pass |
| UI | 0 / 0 | 0 / 0 | Pass |
| Traefik 3.8.0 | 7 / 0 | 7 / 0 | Unresolved |
| PostgreSQL 19.0 | 27 / 1 | 98 / 2 | Unresolved |
| Redis 8.12.0 | 1 / 0 | 51 / 0 | Unresolved |

Remaining application findings are OS-package matches; no final language-package finding remains. An initial build retained pip's vendored SBOM entry for setuptools 70.3.0 and triggered CVE-2025-47273 despite installed setuptools 84.2.1 and absence of the affected `PackageIndex.download` module. Removing the actual unused installer packages eliminated that inventory along with their runtime code; metadata was not selectively removed. Initial and final local reports are retained separately.

PostgreSQL's gate includes 26 Go standard-library matches in the startup helper `gosu` and zstd package findings. Redis 8 actually links libzstd; the earlier Redis 7 reachability assessment cannot be reused. Traefik retains BusyBox/OpenSSL package matches. These observations do not establish non-exploitability. An all-stack security release gate remains unresolved despite the application-image gate passing. Exact IDs, archive/report hashes, and full findings are in the scan evidence.

Redis 8 offers RSALv2, SSPLv1, or AGPLv3; its previous RSALv2/SSPLv1 options remain available. Record the applicable choice and distribution obligations; no license was elected by this update. See the [tagged license](https://github.com/redis/redis/blob/8.12.0/LICENSE.txt). Updated wheel metadata retains MIT for Pydantic, LGPL-3.0-only for psycopg/binary, **MPL-2.0 AND (Apache-2.0 OR MIT)** for orjson, and BSD-3-Clause AND ISC for ijson. These are metadata/notices observations, not legal clearance; [license evidence](../engineering/evidence/2026-12-03-latest-images-licenses.json) preserves the exact expressions and notice hashes.

## Review and next step

Separate agents independently reviewed the final image/config/runtime patch and test-storage change, then reproduced runtime checks and reviewed migration instructions. The runbook's count query, ingress restriction, bootstrap quiescence, and checksum verification were corrected and rechecked. The final review and command outcomes are recorded in the [work log](../engineering/work-log.md).

Rehearse the documented migration on the intended deployment's restored backups and obtain remediated service images before claiming an all-stack advisory gate pass. No live vendor collection, native Windows execution, sustained capacity/fault/HA campaign, remote CI run, image publication, or production rollout was performed.
