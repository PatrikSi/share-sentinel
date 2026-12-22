# Dependency and image maintenance

The direct manifests describe the reviewed dependencies. The committed `.lock`
files contain the complete name/version/hash trees used by builds and CI. A
Python version or operating-system change needs a separate target lock and native
validation; a successful resolver or wheel download is not platform support.

## Install and update

Linux application/test targets use Python 3.15. Windows collector 3.14 remains
supported; Windows 3.15 is a CI candidate until native installation, broker import
and contract tests pass. Live WAM authentication still needs a controlled Windows
session and tenant; mocked MSAL tests do not establish it.

For example, from `api/` in a fresh Python 3.15 virtual environment:

```sh
python -m pip install --require-hashes -r requirements-build.lock
python -m pip install --require-hashes --no-build-isolation -r requirements-dev-linux-py315.lock
```

Production Docker builds use `requirements-linux-py315.lock` instead. A Windows
collector uses `requirements-dev-windows-py314.lock` (or the explicit py315
candidate). Build isolation is disabled so source-only dependencies such as
Impacket use the pinned build-tool lock rather than fetching an uncontrolled
build environment. Docker images remove pip/setuptools/wheel after installation;
application package license files remain installed.

To update dependencies, create a separate maintenance environment at the
repository root and install the reviewed tooling:

```sh
python -m venv .venv-maintenance
# Activate the environment using the command appropriate to your shell.
python -m pip install --require-hashes -r scripts/requirements-tools-linux-py315.lock
python scripts/dependencies.py compile
python scripts/dependencies.py check
python scripts/audit-dependencies.py --output-dir /tmp/share-sentinel-python-audit
```

Change direct manifest pins first. `compile` keeps existing transitive versions
where possible; `compile --upgrade` deliberately refreshes them. `--component`
and `--target` bound an application update. An unfiltered compile also regenerates
the audit/build-tool locks and their identical copies in the three Docker build
contexts. Tooling is pinned to uv 0.14.0 and pip-audit 2.10.1. The compiler runs
through the active Python environment, so another `uv` on `PATH` is not used.
`check` is offline: it checks manifest fingerprints, exact pins, SHA256 entries
and build-lock copies. Installing with pip's `--require-hashes` verifies the
actual downloaded distributions. Review lock diffs; regeneration is not approval
of a new package, source, maintainer or license.

Dependabot separates security updates, compatible production/development updates
and ungrouped major migrations. Its pip PRs can change direct manifests without
regenerating these custom locks. A maintainer must review the change, regenerate
the affected locks and run the gates; a stale-manifest check deliberately fails
until that happens. Runtime and development manifests plus their locks are all
included in CI cache keys. Cached wheels do not replace hash verification.

## Scheduled advisory evidence

The daily `dependency-audit.yml` workflow and manual dispatch audit every supported
Python lock and the locked npm tree. The image job accepts only exact
`sha-<40 lowercase hex>` application tags, pulls all four applications and pinned Redis,
builds PostgreSQL and Traefik from the checked-out Dockerfiles, refreshes a private Trivy cache, and
retains both full and policy-filtered JSON with artifact/config IDs and database
dates. It starts no application stack and has package-read permission only.

The equivalent local command requires existing registry read access:

```sh
python scripts/audit-images.py --application-tag "sha-$(git rev-parse HEAD)" --output-dir /tmp/share-sentinel-image-audit
```

Use a new empty directory. Registry failures, missing reports, scanner failures
and vulnerability findings stay distinguishable; missing evidence fails the job.
A scanner deadline removes only its own randomly named temporary container.
Mutable `latest` is rejected. No credentials or repository settings are changed
by these tools. A digest/config match identifies an artifact, not exploitability.

The application Trivy gate remains `--ignore-unfixed --severity HIGH,CRITICAL`.
The scheduled job also exposes service-image gate failures. Do not equate this
filtered gate with the full inventory or replace pip-audit with Trivy: their
advisory coverage differs. Preserve raw results and make explicit, owned,
time-bounded mitigation/vendor decisions rather than suppressing whole packages.

On 2026-12-22, a fresh local scan of the previous service pins found 66 fixable
package occurrences in PostgreSQL’s `gosu` helper and 12 in Traefik’s Alpine
packages. The local service builds remove `gosu` and require BusyBox,
`busybox-binsh` and `ssl_client` at 1.38.0-r13 or newer. The seven final local
images had zero occurrences with a fixed version in that database. Unfiltered
results still include distribution advisories, including
[Debian’s libxml2 record for CVE-2026-6653](https://security-tracker.debian.org/tracker/CVE-2026-6653)
on PostgreSQL’s Debian 13 base. Keep tracking vendor updates. The gate does
not establish exploitability or cover a separately built deployment.

For an image refresh, review both Dockerfiles, the Compose local tags and
the `PG_BASE_IMAGE` contract in `api/app/maintenance/backup.py`. Keep the
PostgreSQL base label identical to the actual `FROM` pin. Re-run the
[persistence rehearsal](dependency-failure-testing.md#pinned-service-persistence),
storage refusal, restore, collation and rollback checks. Rebuild the gateway
without a layer cache to include newer signed Alpine packages. The scheduled
job exports each derived image by build ID and fails on build or scan failure.
Record actual IDs and rescan the deployment builds separately.

## Password hash maintenance

The maintained Passlib 1.9.6 continuation replaces 1.7.4. Argon2id defaults remain
64 MiB memory, three passes and four lanes. Pre-upgrade encoded hashes, including
Unicode and long passwords, remain verifiable; no password reset or session
version change is required. Only a valid login for an active, approved user can
rehash lower-cost hashes, under the existing locked user transaction. A hash
with higher memory/time/output parameters is preserved rather than silently
reduced. Malformed/unsupported hashes fail closed. Changing these costs is a
separate reviewed resource/security policy change.

## Version and license review boundaries

The December 20 maintenance batch uses Python 3.15.3, Traefik 3.8.3, Redis 8.12.2
and the refreshed PostgreSQL 19.0 digest. Python dependencies include FastAPI
0.168.3, Uvicorn 0.58.0, SQLAlchemy **2.0.59** (retaining 2.0), Psycopg 3.3.10,
Alembic 1.20.1, settings 2.16.4, multipart 0.0.37 and MSAL 1.40.0. Orjson is
removed because the product did not use it and current advisories listed no
patched version. Redis-py remains 5.3.1: the 8.x client changes protocol defaults
and needs its own stream/lease/error/retry interoperability review. Its older
version is not itself a current advisory finding. SQLAlchemy 2.1 and other major
migrations remain separate decisions.

Container bases, top-level dependencies and tooling versions require fresh
primary-source checks at every update. Exact locks/installed inventories and
build SBOMs must accompany release evidence; rebuilding with new OS packages
requires a new build-input commit/image set, never overwriting an old SHA tag.

Engineering license evidence for changed dependencies was checked against the
exact wheel's metadata and bundled license files, not project names. New or
changed runtime inputs below are unmodified Python packages in distributed
containers/collector environments; uv and pip-audit are maintenance tools rather
than application runtime additions.

| Input | Exact-version license evidence | Distribution action |
|---|---|---|
| Passlib 1.9.6 | BSD-3-Clause; wheel `licenses/LICENSE`, including bundled-component notices | Retain complete package license/copyright notices. |
| OpenTelemetry API 1.46.2 (FastAPI transitive) | Apache-2.0; wheel license | Retain license and any supplied notices; no telemetry exporter was added. |
| cryptography 51.0.1 | Apache-2.0 OR BSD-3-Clause; wheel carries both texts | Preserve bundled texts/notices and downstream native-library inventory. |
| uv 0.14.0 | MIT OR Apache-2.0; official wheel carries both texts | Preserve tool attribution when redistributing the tool; it is not shipped in app images. |
| pip-audit 2.10.1 | Apache-2.0; official wheel license | Preserve tool license if redistributing the tool. |
| pymsalruntime 0.20.8 Windows wheel | MIT; bundled Microsoft copyright/license | Retain wheel notices for collector distributions; native authentication remains a separate validation gate. |
| Psycopg 3.3.10 | LGPL-3.0-only; wheel license | Keep existing LGPL distribution/source obligations visible for the actual binary packaging; no legal clearance is inferred. |
| email-validator 2.4.0 | Unlicense; exact wheel license | Retain the supplied text; do not infer terms from older versions. |

No existing notice or license was removed, no commercial terms were accepted,
and the repository's Apache license is unchanged. This table is engineering due
diligence with distribution obligations pending release review, not blanket
license clearance or a complete legal assessment of bundled native libraries,
service images or transitive notices. Retain the full installed license files
and generated SBOM; recheck source/notice obligations against what is actually
published. Primary sources include the exact PyPI release metadata/archives,
[Passlib's continuation](https://github.com/notypecheck/passlib),
[uv's compile documentation](https://docs.astral.sh/uv/pip/compile/), and the
[official Redis security release](https://github.com/redis/redis/releases/tag/8.12.2).

### Separate browser profiling dependencies

The developer-only `scripts/browser-profiling` package locks Playwright and its single transitive package, playwright-core, to1.65.1. Neither is added to the UI runtime or application container. The lock includes exact npm archive integrities. Their installed authoritative `LICENSE` files are byte-identical (SHA256 `45873d00a0dd243596deb4aa23b2493b3d1f0671921bf2538ea431d7380220eb`), as are their `NOTICE` files (`6d602191187b35b9b01d2cffa01c8469c2c8d9de8a96f1bf868e0f264f51c81d`). Both carry Apache-2.0 terms and Microsoft/Google copyright; NOTICE retains Microsoft and derived Puppeteer attribution. [Pinned upstream text](https://github.com/microsoft/playwright/blob/v1.65.1/LICENSE), [review inventory](engineering/evidence/2026-12-20-browser-profiling.json).

Engineering disposition: local developer use reviewed; redistribution obligations remain pending for the exact artifact being distributed. Preserve the complete supplied license, copyright and NOTICE texts, identify modifications if any are made, and retain the patent/trademark terms. The installed packages are unmodified. No additional commercial terms were accepted and the repository license is unchanged. This inventory does not declare every browser or operating-system component Apache-licensed.

The pinned upstream Playwright image supplies the browser/system packages and their own notices. The December20 cohort used it directly. The December21 bounded workflow-handoff preparation builds a separate local tool image from the same exact base plus the existing locked Playwright packages; that tool image is not published. A future redistributed tooling installation/image requires its actual package/native inventory, SBOM, notices and any applicable source materials to be checked at publication. Recheck this register when the lock or browser digest changes. Maintainers own that release check; no blanket license or legal clearance is inferred. The retained successful npm audit reports zero advisories for the two locked Node packages; it does not assess the entire browser image. The original successful npm-ci raw log was not retained, so inventory verification relies on the actual installed metadata/tree and license/NOTICE hashes rather than an invented installation log.

### Separate static-analysis dependencies

The dedicated `scripts/security/requirements.txt` and Python3.15 hash lock add Bandit1.9.4 with Markdown-it-py4.4.0, Mdurl0.1.2, Pygments2.21.0, PyYAML6.0.5, Rich15.0.0 and Stevedore5.10.0. Gitleaks8.30.1 is a fixed checksum-verified Linux/amd64 release binary. None is added to application/runtime manifests or images. Unfiltered dependency compilation/checking and the audit command include the new nested lock; targeted component updates retain their existing scope.

Installed authoritative license texts/metadata were inspected: Apache-2.0 for Bandit/Stevedore, MIT for Markdown-it-py/Mdurl/PyYAML/Rich and Gitleaks, and BSD-2-Clause for Pygments. Retain the supplied LICENSE/AUTHORS texts, Markdown-it and Joyent/Node derived notices, and Gitleaks copyright2019ZacharyRice when distributing these tools. [Tool instructions](../scripts/security/README.md) and [exact inventory/evidence](engineering/evidence/2026-12-21-source-security.json) record their hashes. No scanner source/binary is vendored or published here. This developer-use inventory does not approve future redistributions or every native dependency. The fresh fifteen-lock pip-audit2.10.1 run on December21 reports zero known advisories, including this seven-package environment; native Windows and image package inventories remain distinct.


### December21 final local image refresh

The final local audit used Trivy0.77.0 with a fresh database updated at `2026-12-21T01:14:49.407888215Z` and downloaded at `2026-12-21T01:51:35.462825221Z`. It scanned exact owned Docker-save archives with no Docker socket or network during analysis. Both unfiltered vulnerability inventories and the existing `--ignore-unfixed --severity HIGH,CRITICAL` gate are retained. The daemon-reported image object/index IDs and exported config digests differ; each report was checked against the actual saved config bytes. [Exact image, archive, database and report evidence](engineering/evidence/2026-12-21-final-images.json) records all seven artifacts.

| Exact local candidate | Fixable HIGH / CRITICAL | Full HIGH / CRITICAL |
|---|---:|---:|
| API (merged backend with secure heartbeat) | 0 / 0 | 51 / 0 |
| Worker (merged backend with secure heartbeat) | 0 / 0 | 51 / 0 |
| Collector (final E5 artifact) | 0 / 0 | 56 / 0 |
| UI (final accepted inventory/RUN integration) | 0 / 0 | 0 / 0 |
| Traefik3.8.3 | 3 / 0 | 3 / 0 |
| PostgreSQL19.0 | 30 / 1 | 103 / 2 |
| Redis8.12.2 | 0 / 0 | 50 / 0 |

The application gates pass; the service gates remain visibly unresolved. Traefik retains BusyBox advisory `CVE-2026-124747` in three packages (installed1.38.0-r9, scanner fixed version1.38.0-r12). PostgreSQL retains the Go stdlib matches in `gosu`, including one fixable CRITICAL finding. Its unfiltered inventory retains another CRITICAL finding. Preserve specific upstream/mitigation decisions before intended rollout; previous bounded source triage is not proof of non-exploitability. No findings were suppressed.

Two audit preparation attempts failed before any image scan because initial scratch/database limits were below the measured database requirements. Those failures remain distinct from the successful third attempt. A separate reviewer checked all14 report hashes, severity counts, config identities and exit statuses. All newly owned scanner containers and tar scratch were removed; private reports and caches remain. These are local candidate observations, with no publication, deployment, all-stack security clearance, or license election. The dedicated local browser tool retains the previously reviewed Playwright/core1.65.1 LICENSE/NOTICE texts; its installed metadata and source lock match are recorded separately from pending actual browser acceptance.
