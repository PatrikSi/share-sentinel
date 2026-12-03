# Comprehensive code review — 2026-12-03

Baseline: `827b0f608b0f269e7938af9e773750c38ee69bf5`, clean `dev` checkout. Work mode: review, implementation, and isolated verification. The user authorized fixes and local commits as `Patrik <patrik@local>`; no push or deployment to an existing environment is authorized or performed.

## Scope and method

Four agents divided source ownership among API, frontend, collector/worker, and lead integration/deployment work. Review traced the workflows below against source, ADRs, tests, and failure behavior. This is a broad engineering review, not proof that every possible input, interleaving, vendor configuration, or accessibility requirement is correct.

| Area | Source review and verification scope |
| --- | --- |
| Authentication and authorization | Cookie/CSRF sessions, refresh/session invalidation, OIDC binding/error paths, API token roles/scopes, sysadmin and project boundaries, authorization during long operations. |
| Uploads and persistence | Streaming and immutable publication, checksum reconciliation, cancellation, stale credentials, duplicate delivery, database/queue/storage ownership and cleanup. |
| Inventory and evidence | Query/cursor validation, exports, bounded JSON admission, saved investigations, retained history, comparison compatibility, direct/observed/computed evidence distinctions. |
| Worker | Framing/integrity, resumable checkpoints, stale work recovery, poison input, comparison continuation, monitoring coverage, shutdown, heartbeat behavior. Existing focused/full tests passed; no further confirmed worker code defect required a change. |
| Collectors | SMB/NFS bounded observations, Graph URL/request boundaries, token refresh, delta checkpoint/publication, direct upload and ambiguous retries. |
| UI workflows | Login/account, projects/import, inventory/run explorer, sources/history, findings/comparisons, IAM/tokens/audit, asynchronous state, permission recovery, errors and one-time secrets. |
| Accessibility and layout | Shared dialogs/sheets, keyboard containment/restoration, disclosures, labels, contrast, desktop and narrow-screen browser checks. Automated checks supplement source review; they do not establish WCAG conformance. |
| Operations and supply chain | Compose networking/storage/health, bootstrap/runtime settings, supported build tooling, pinned dependencies, application/service-image vulnerability audits, upgrade notes and license evidence. |

## Confirmed application findings and fixes

Severity reflects practical impact in the supported deployment. Tests use synthetic data and mocked providers unless expressly identified as PostgreSQL or browser execution.

| ID / severity | Finding, affected code, and resolution | Regression evidence |
| --- | --- | --- |
| R01 Medium | Long uploads used cached authorization after revocation. [deps.py](../../api/app/deps.py#L140) and upload publication now refresh account/session/token, scopes, and membership before selecting an artifact. | Credential-state tests, upload cleanup tests, and four real PostgreSQL publication cases. |
| R02 Medium | Inventory and global audit CSV streams continued after authorization changes. Later database batches now recheck credentials, project/scope access, and sysadmin rights. Delivered bytes cannot be retracted. | Inventory/settings stream tests cover denial, terminal failure auditing, and cleanup. |
| R03 Low | Non-finite JSON numbers and invalid UTF-8 diagnostic values broke validation-error serialization, returning 500. [error_handlers.py](../../api/app/error_handlers.py) now preserves structured 422 responses. | Login validation tests reproduced failure before the fix. |
| R04 Low | Fractional/infinite integer cursor values truncated or raised uncaught exceptions. [pagination.py](../../api/app/pagination.py#L39) rejects them as invalid cursors. | Cursor/parser tests cover types, ranges, and non-finite values. |
| R05 High | Graph and API redirects bypassed validated destination/request boundaries; HTTP 307 could forward artifact bytes. Both collectors now refuse implicit redirects and close rejected responses with bounded diagnostic messages. | Real requests sessions with in-memory redirect adapters verify only one destination is contacted. |
| R06 High | A retry after lost upload acknowledgement could replace already accepted evidence. [collector upload](../../collector/share_sentinel_collector.py) now uses create-only delivery and confirms accepted status plus matching SHA-256. | Simulated accepted-then-timeout cases fail on baseline; different digests remain unconfirmed. |
| R07 Medium | Graph forced/proactive refresh could return the same cached rejected or expiring MSAL token. Confidential providers evict application access tokens; delegated refresh bypasses the access-token cache. | Six provider/refresh scenarios; installed MSAL implementation independently inspected. |
| R08 Medium | NFS partial reads reset a full socket timeout, extending scans/drain under trickle responses. Reads and fragments now share a monotonic exchange deadline. | Byte-trickle and fragment deadline tests fail before and pass after. |
| R09 Medium | Late finding/source mutations could replace another selected detail. Responses now retain target/project/mount identity and pending mutations are serialized. Draft initialization occurs before interaction. | Page tests exercise deferred completion while another record is selected. |
| R10 Medium | Finding bulk selection survived filter changes and failed reads. Selection and cursors now reset; actions require a confirmed current queue page. | Filter/failure/deferred-read tests verify no stale bulk write. |
| R11 Medium | Mutation errors falsely guaranteed rollback or completed reload. Messages now name the target, explain ambiguous delivery, and distinguish requested refresh from confirmed state. | Timeout/recovery message assertions. |
| R12 Medium | Concurrent IAM lifecycle/membership operations and stale user details could remain actionable. Mutations are serialized; failed refresh clears unconfirmed detail. | Create/detail tests cover duplicate submissions and refresh failure. |
| R13 Medium | Password/logout-all success left the current browser locally authenticated and routing could lose the confirmation. The UI now returns to sign-in with a fixed session-change notice. | Account tests plus actual App/router/auth-store regression and browser logout-all workflow. |
| R14 Medium | Another token issuance/rotation could discard an undiscarded one-time secret. Further issuance/rotation now waits until the secret is stored/dismissed. | Token administration regressions. |
| R15 Medium | Malformed list/pagination envelopes became empty successful results. Shared pagination and monitoring lists now expose recoverable read errors. | API helper and page malformed-envelope cases. |
| R16 Low | Validation messages omitted invalid fields; network failures omitted mutation-delivery ambiguity. Messages now include bounded field/message details, request IDs, and method-aware recovery. Submitted input/context is not rendered. | Bounded-fetch and API error tests. |
| R17 Low | Unavailable or invalid browser theme storage could break login/shell initialization. Storage is optional and stored theme values are validated. | Theme/login regressions. |
| R18 Low | Transient role reads stranded action controls until browser reload. Sources, Findings, and Comparison expose permission retry and block writes while confirmation is pending. | Four retry/unknown-permission regressions; independent 14-test page pass. |
| R19 Medium | Modal focus included hidden/disabled controls, lost containment/restoration, mishandled layered Escape/scroll ownership, and omitted native disclosure summaries. [modal-focus.ts](../../ui/src/lib/modal-focus.ts) now coordinates dialogs/sheets and respects closed disclosures. | Five modal regressions; independent review caught and rechecked the disclosure fix. |
| R20 Medium | Uppercase production hostname generation produced host/origin settings that rejected canonical browser requests. [bootstrap.sh](../../bootstrap.sh) now normalizes DNS names. | Script integration test failed before and passed after; actual TrustedHostMiddleware check. |
| R21 Medium | UI runtime settings accepted protocol-relative API URLs, bare-root/dot-segment prefixes, and multiline JavaScript string continuations despite requiring same-origin paths. [runtime-config.sh](../../ui/docker-entrypoint.d/40-runtime-config.sh) now validates whole values and normalizes trailing API slashes. | Negative image checks include control characters and cookie/header injection; trailing-slash and dotted-version prefixes normalize safely. CI/release run the checked-in runtime validator. |
| R22 Medium | Browser review identified unreadable muted text, accessible names inconsistent with visible control text, and narrow-screen page overflow. Shared styles and relevant labels now preserve readable controls and contained table scrolling. | Chromium/axe and measured desktop/mobile browser recheck. |
| R23 Medium | A delayed request could refresh/replay after a different sign-in, or invalidate the newer session. Client request/refresh handling now binds work to an authentication generation across logout/login transitions. | Deferred JSON, blob, upload and authentication-store regression cases; same-session refresh remains supported. |

## Dependencies, images, and remaining gate

Updated exact Python pins to PyJWT 2.15.1 and HTTPX2 2.12.0, whose distribution pins HTTPCore2 2.12.0. Updated React Router DOM to 7.18.7, Vite to 8.4.1, Vitest to 4.1.12, and affected npm transitives. The [PyJWT changelog](https://github.com/jpadilla/pyjwt/blob/2.15.1/CHANGELOG.rst) and [Vite release](https://github.com/vitejs/vite/releases/tag/v8.4.1) were checked alongside fresh dependency audits. Advisory presence was not treated as proof that every vulnerable upstream feature was exposed by this app.

Node 20 is EOL in the [official release table](https://nodejs.org/en/about/previous-releases). UI builds now use Node 24.23.0; CI/release use Node 24. The runtime UI remains Nginx.

Official service pins advance to Traefik 3.7.20, Redis 7.4.12, and PostgreSQL 16.16. Same PostgreSQL major/distro family is preserved. Read [PostgreSQL upgrade notes](https://www.postgresql.org/docs/release/16.16/) before upgrading existing data, including applicable reindex requirements. No product schema migration is added by these fixes.

Trivy 0.72.0 used database metadata updated 2026-12-03 07:07:50 UTC, with `--ignore-unfixed --severity HIGH,CRITICAL --scanners vuln`. All four application images pass that scoped gate. **The official service images do not pass an all-stack zero-finding gate:**

Counts below are package/advisory matches, not a count of unique remotely exploitable vulnerabilities.

| Image | Previous HIGH / CRITICAL | Updated HIGH / CRITICAL | Residual scope |
| --- | --- | --- | --- |
| Traefik 3.6.9 → 3.7.20 | 95 / 5 | 7 / 0 | Alpine BusyBox/OpenSSL packages; configured static Go HTTP path has no demonstrated affected parser/service path. |
| Redis 7.4.9 → 7.4.12 | 17 / 3 | 6 / 0 | PAM/zstd/zlib package advisories; Redis server does not dynamically link those affected libraries in this image. |
| PostgreSQL 16.14 → 16.16 | 151 / 13 | 27 / 1 | 26 Go standard-library matches in startup-only `gosu`, plus zstd package findings. Complete absence of a reachable PostgreSQL zstd input path was not established. |

This is reachability triage, not a vulnerability suppression or security clearance. Newer Traefik 3.8.0 and alternative Redis/PostgreSQL distro tags were also scanned and did not eliminate the advisory set; PostgreSQL Bookworm increased it. No arbitrary musl/glibc data migration or custom infrastructure-image publication system was introduced. **Before an all-stack security release claim, obtain refreshed/remediated vendor images or separately reviewed derived images, then repeat image and deployment gates.** Machine evidence is retained with the review artifacts; no scanner failure was counted as a pass.

License checks inspected exact package/wheel license files and metadata: updated direct JS/PyJWT packages retain MIT terms; HTTPX2/HTTPCore2 retain BSD terms; existing build transitives include Apache-2.0, ISC, CC-BY-4.0 data, and MPL-2.0 code. Newly locked optional tools have upstream MIT evidence, including [Rolldown's pinned license](https://raw.githubusercontent.com/rolldown/rolldown/v1.3.4/LICENSE). Dependencies were not relicensed and notices were not removed. Distribution must retain applicable notices/source obligations; no blanket legal clearance or new redistribution policy is asserted.

The [retained image audit](../engineering/evidence/2026-12-03-image-audit.json) records scanner metadata, exact image configuration IDs, and outstanding advisory/package versions.

## Validation and independent review

Final command outcomes, reviewed fingerprints, browser results, and remaining platform limitations are recorded in the accompanying engineering work log. API tests include every optional PostgreSQL URL configured against a disposable PostgreSQL 16 instance. Node 24 builder-stage tests and real synthetic Compose ingests supplement host component tests. UI screenshots and automated accessibility checks cover selected workflows, not every screen/state or assistive technology.

Run the API test suite from a source checkout (or mount that checkout into the test container). Bootstrap/tooling integration tests require sibling repository files that are absent from an application-only image; the release checklist now states this explicitly.

API and collector authors reviewed one another's final patches. The API reviewer independently checked UI workflow fixes and the permission-recovery delta. The UI reviewer independently checked the lead's modal implementation, reported its disclosure defect, and rechecked the corrected files. The collector reviewer independently checked bootstrap/runtime validation and image audit results. Reviews remained read-only; fixes were revalidated by their owners.

Known verification limits: no live SMB/NFS/Graph or Entra/OIDC deployment, native Windows broker execution, real customer evidence, sustained capacity campaign, HA/restore certification, external CI run, publication, or production rollout. Unit provider mocks and synthetic PostgreSQL/browser checks are not vendor-platform passes. Existing passlib/Argon2 deprecation notices and Vite's future config-loader notice remain toolchain maintenance items.

## Suggested next features

These are proposals, not fixes silently added to this change:

1. Durable webhook/email notifications for new or reopened findings, overdue sources, and expiring accepted risk, with bounded retries and delivery history.
2. Finding SLAs and team triage queues: due dates, escalation, assignment groups, and saved queue views, preserving revision and project controls.
3. Reviewed per-project policy settings: enablement, severity and bounded thresholds for existing built-in policies, with versioned changes and a preview against retained evidence.
4. Operator-managed retention and backup/restore workflows: dry-run plans, protected evidence, visible completion/failure history, and scheduled execution under explicit deployment policy.
5. Provenance-bearing identity/group snapshots as a separately designed input to access explanations; retain `unknown` until completeness, inheritance, and provider semantics justify computation.
