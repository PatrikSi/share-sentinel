# Next improvement programme — assessment and plan, 2026-12-20

Source baseline: `524304dd7a7648ca6ff04b6ef830d190bd61aa9e`, version 2.0.0, matching fetched `origin/main`. The last successful remote [CI/CD run](https://github.com/PatrikSi/share-sentinel/actions/runs/47164748670) is historical evidence from December 3; it is not a December 20 vulnerability assessment.

Work mode: assessment, isolated measurement, and planning. No application changes, upgrades, deployment, active penetration/fault/load campaign, model execution, or new feature implementation were performed. Share Sentinel remains a self-hosted, project-scoped evidence application; no managed-SOC product profile is inferred. Priorities below distinguish confirmed defects, maintenance work, missing verification, and proposed capabilities.

## Recommendation

Deliver a security/maintenance foundation first, then performance improvements and modularisation with regression coverage. Extend the existing analyst workflow with durable notifications, triage/SLA support, policy configuration, and operator lifecycle tooling. Run a bounded local-AI feasibility evaluation alongside that programme, with integration gated on authorization, resource isolation, and demonstrated usefulness. Identity/group snapshots remain a separately designed larger capability.

This is one programme delivered as reviewed, testable increments. It is not a proposal for a rewrite, a new orchestration platform, or a single unreviewable release. Effort labels S/M/L are relative planning uncertainty, not delivery commitments.

## Outstanding proposals from the previous review

The five proposals in the [December 3 review](2026-12-03-comprehensive-code-review.md#suggested-next-features) were suggestions, not implemented commitments. Source reconciliation gives:

| ID / proposal | Status | What already exists | Remaining complete slice |
|---|---|---|---|
| F1 Durable webhook/email notifications | absent | Finding occurrences/audit, source freshness and accepted-risk expiry | Transactional outbox, project destinations, bounded retry/deduplication, delivery history, redrive, secret rotation and failure visibility. |
| F2 Finding SLAs and team triage queues | partial | Per-user assignment, revisions, accepted-risk expiry, filters and atomic bulk actions | Project teams, due dates/SLA policy, saved queue views, overdue/escalation state and notifications. |
| F3 Per-project policy configuration | partial | Seven versioned built-in policies and durable findings | Reviewed enablement/severity/threshold overrides, revision controls, bounded preview, immutable configuration history and rollback. |
| F4 Managed retention and backup/restore operations | partial | Dry-run/apply retention CLI, reviewed plan fingerprints, live-evidence protection, artifact reconciliation and migration runbooks | Operator-controlled schedules, run/result history, alerts, coordinated backups and repeatable restore acceptance. |
| F5 Provenance-bearing identity/group snapshots | absent | Principal/grant evidence and deliberately conservative access explanations | Versioned provider snapshots, identity authority/completeness/expiry, bounded nested/cyclic membership and inherited-permission semantics. |

Recurring sources, findings, materialized comparisons, retained source history, evidence reports, scan-batch import and OIDC login are already implemented. Native MFA, SCIM, HA, automatic collector execution and a general policy language are documented exclusions, not silently added requirements. In particular, keep collector credentials and scheduling outside the server unless a new approved decision replaces [ADR 0007](../adr/0007-continuous-monitoring-and-findings.md).

## Fresh findings and evidence boundaries

### Security and dependency freshness

1. **P1: report snapshot session freshness is inconsistent.** `api/app/services/evidence_reports.py:274` rechecks membership/account state and API-token state, but returns for session actors without the shared session-version/session-ID checks in `api/app/deps.py:140`. An ordinary mocked helper probe accepted four stale states—changed session version, revoked/missing/expired refresh session—that the shared helper rejected. Initial route authentication still occurs; this is a bounded in-flight invalidation gap, not an unauthenticated-access claim. Fix before extending long-lived evidence reuse, caching or AI. Preserve the report path's bounded token-scope projection when sharing authorization logic. Native PostgreSQL/ASGI race verification is still required.
2. **P1: an unnecessary installed dependency now has advisories.** Fresh `pip-audit` reports four PYSEC advisories against `orjson==3.13.0`, with no fixed version listed. Repository search found only its requirements pin, no imports or configured `ORJSONResponse`; the app uses the default JSON response path. Remove the unused dependency after validating JSON/error/export behaviour, rather than inventing a replacement parser or assuming a downgrade is safe. See the [PyPA advisory records](https://github.com/pypa/advisory-database/tree/main/vulns/orjson). This is installed-component exposure; no vulnerable application call path was demonstrated.
3. **P1: refresh service/security patches.** Official [Redis 8.12.2 release notes](https://github.com/redis/redis/releases/tag/8.12.2) explicitly identify security fixes. Current pins are Redis 8.12.0 and Traefik 3.8.0. Same-family candidates include Redis 8.12.2 and Traefik 3.8.3; PostgreSQL 19.0 also has a refreshed image digest. Keep storage/distro conventions and validate upgrades on synthetic persistent volumes.
4. **Maintainer-response gap:** a fresh read-only GitHub query still reports private vulnerability reporting disabled. Enable and test the intended private reporting path before claiming that public-release checklist item complete. No repository setting was changed. Published-image access also remains an operator decision: anonymous access to the four exact SHA references returned unauthorized.

Fresh Linux dependency resolution found the four `orjson` advisories in the API tree; worker and collector audits found none. The locked npm tree audit found none. These results do not cover every Windows-only dependency or establish exploitability. A fully current supported-version inventory belongs in the maintenance work below.

Trivy 0.77.0 used database metadata updated **2026-12-20 13:09:48 UTC**. The table counts package/advisory occurrences, not unique vulnerabilities or remotely reachable attacks. The gate is `--ignore-unfixed --severity HIGH,CRITICAL`; full reports retain other findings.

| Exact artifact scope | Gate HIGH / CRITICAL | Full HIGH / CRITICAL | Interpretation |
|---|---:|---:|---|
| Fresh assessment-rebuilt API | 0 / 0 | 51 / 0 | Not the published/deployed image; OS findings remain. |
| Fresh assessment-rebuilt worker | 0 / 0 | 51 / 0 | Same boundary. |
| Fresh assessment-rebuilt collector | 0 / 0 | 56 / 0 | Same boundary. |
| Fresh assessment-rebuilt UI | 0 / 0 | 0 / 0 | Limited scanner result. |
| Pinned Traefik 3.8.0 | 21 / 0 | See retained report | Gate fails. |
| Pinned PostgreSQL 19.0 digest | 44 / 1 | See retained report | Gate fails; helper/OS matches need separate triage. |
| Pinned Redis 8.12.0 | 9 / 0 | See retained report | Gate fails. |

The four application candidates were rebuilt from `git archive` of the baseline with fresh package installation/OS updates, not substituted for the immutable GHCR artifacts. Published images could not be freshly scanned without registry access. Trivy did **not** report the four `orjson` advisories even in its unfiltered reports, while pip-audit did: this is a coverage/database difference, not solely the unfixed filter. Keep complementary scans and record both full inventory and policy-gate outcomes.

Same-family candidate scans reduced the service gate to Redis 8.12.2 **0**, Traefik 3.8.3 **3 HIGH** package matches, and refreshed PostgreSQL 19.0 **30 HIGH/1 CRITICAL** matches in `gosu`'s Go standard library. These are candidate observations, not applied upgrades or blanket clearances. Reassess reachability and vendor remediation; do not suppress a whole helper/package merely because it runs at startup.

### Loading, requests and maintainability

Measured using an isolated current-source build on exact Node 26.14.0, and a private Nginx header probe:

| Observation | Evidence / implication |
|---|---|
| Initial JS **391,849 B**, CSS **203,160 B** | Roughly 595 kB before route chunks; byte sizes are not browser latency. |
| `Accept-Encoding: gzip` still receives raw assets | Bundled static compression is absent. Hashed assets already have long max-age; shell/runtime/startup files already revalidate, and missing assets correctly return 404. |
| Eight feature routes already use `lazy`/`Suspense` | Extend existing splitting to eager account/settings/dashboard imports; do not claim splitting is absent. |
| Private splitting experiment: entry **226,242 B**, about **42% smaller** | Build-only result. Inventory's static JS closure fell 539,287→394,421 B, but requests rose 6→9; a browser waterfall/fallback check is required. |
| Dashboard list pagination/search/status changes reload three unchanged insight endpoints | Decouple these reads before introducing a general cache. Source-derived request counts are not measured network latency. |
| Active dashboard cycle makes four requests, then waits four seconds after settlement | Adapt polling to visible/active work and coordinate subscribers rather than poll every mounted consumer independently. |
| Materialized item aggregates and bounded paging already exist | Profile correlated counts, substring search and summary decoding before changing SQL or adding distributed caches. |
| Large responsibility concentrations | Worker main 13,231 lines; collector 6,774; API runs 3,139/inventory 3,076; UI inventory 2,961/run detail 2,679. Size is a reviewability signal, not proof of a defect. |

Ordinary authenticated inventory/monitoring JSON has no blanket cache-control declaration. Auth/Set-Cookie responses and sensitive exports/reports do have explicit protections; there is no configured shared HTTP API response cache. Establish an explicit response policy before adding caching.

## Workstream A — security and supply-chain maintenance

**A1 / P1 / S–M:** fix the report freshness invariant, remove unused `orjson`, and add regression coverage. Acceptance: valid sessions still work; logout/password-reset/session expiry or revocation before the report snapshot denies before evidence reads; project/scoped-token rules and bounded scope loading remain correct; JSON/CSV/HTML/error contracts and generation audit stay intact. Run real PostgreSQL/ASGI ordered-race cases in addition to the mocked probe.

**A2 / P1 / M:** patch pinned services and runtime/build bases in coherent batches. Verify exact tags/index digests, Linux amd64 support, release notes, license/notices and supported Python/Node versions. Rehearse PostgreSQL data-directory refusal, migrations/index/collation caveats, Redis AOF/groups/pending/TTL/restart, gateway limits, Nginx runtime config and full ingest. Record the residual service-image decision explicitly. New OS packages require a new source/build-input commit and immutable SHA image set; never overwrite a previously published SHA tag.

**A3 / P2 / M:** resolve transitive dependencies reproducibly for Linux Python 3.15 and the supported Windows collector environment; retain runtime/development distinctions and hashes. Include both runtime and development manifests in pip cache keys, pin/record the auditor version with reviewed updates, and split Dependabot security/patch/minor groups from major migrations. A cache-key issue is a maintenance/reuse issue, not proof that pip ignored a changed pin. Add scheduled advisory checks of supported manifests and exact deployed/commit image references, with freshness metadata and actionable ownership. Keep existing PR/main audits and registry re-pull/smoke gates. An audit failure without an available fixed version must still become a tracked removal/mitigation decision.

**A4 / P2 / M:** separate security fixes, compatible maintenance, and major migrations. Candidates include Node 26.15.1, Python 3.15.3, Nginx 1.31.11, psycopg 3.3.10, React Router 7.18.8 and Node 26 type definitions. SQLAlchemy 2.1, newer FastAPI, React 19, Tailwind 4, jsdom and test-framework majors need separate compatibility justification; an outdated package is not automatically vulnerable. Refresh this list before implementation.

**A5 / P2 / M:** retire the pinned Passlib 1.7.4 maintenance debt without forcing password resets. Compare the maintained [Passlib continuation](https://pypi.org/project/passlib/) (current 1.9.6) with a small direct Argon2 adapter, verify provenance and old encoded-hash compatibility, malformed-hash handling, successful-login rehash policy and CPU/memory cost. Do not describe the entire current Passlib project as unmaintained. Revisit Windows Python support: [pymsalruntime 0.20.8](https://pypi.org/project/pymsalruntime/0.20.8/) now provides CPython 3.15 Windows wheels; installation/import/native CI and controlled real WAM evidence must precede a support claim or removal of the documented 3.14 exception.

## Workstream B — an explicit security validation programme

**B1 / P1 / M:** build a traceable authorization matrix: anonymous/disabled/unapproved/session/token actors × project roles/scopes × same/cross-project object IDs, reads, mutations, exports, reports, history, IAM, sources and findings. Keep positive controls. Every denied case must leave no unauthorized data, count, metadata or database mutation.

**B2 / P1 / M–L:** ordered revocation and concurrency cases using real ASGI/PostgreSQL/Redis: revoke between authentication and publication/snapshot/export batch; race refresh consumption and last-admin changes; retry lost upload acknowledgement and duplicate queue delivery. Assertions cover boundary denial, immutable artifacts, audit outcomes, lease release and no cross-identity replay.

**B3 / P1 / M:** a bounded hostile-input corpus for query/cursor grammar, raw/multipart/gzip/NDJSON, nested/large JSON, filenames/paths, HTML/CSV output and error redaction. Include local mock-IdP OIDC/CSRF/origin/redirect/timeout/key-rotation protocol cases using established libraries and test-owned keys. Assert resource limits, controlled errors, safe output and truthful unknown/incomplete states.

**B4 / P2 / M–L:** separately authorized dependency-failure and recovery tests: two API processes with Redis unavailable, admission leases, interrupted comparison/retention, artifact unlink failure, and restore to a fresh target. The current bounded login-rate fallback is process-local during Redis errors; document/test that distinction instead of implying a global outage throttle.

Execution proposal: a disposable loopback-only project at a fixed commit/digest set, distinct volumes, two synthetic projects, local mock IdP/outbound sink, no customer inputs or external scanning. Start with at most four clients, 1,000 requests/64 MiB per case and bounded per-case/run duration; lower upload limits for boundary tests. Stop on out-of-scope traffic, secret leakage, unexpected project access or host headroom breach. These are proposed limits, not an executed campaign. Convert deterministic findings into normal PR regressions; add reviewed static/secret scans as complements. Native Windows tests with mocked MSAL do not establish live WAM authentication.

## Workstream C — loading time, request cost and caching

**C1 / P1 / M:** capture a baseline before changing query behaviour: cold/warm login, dashboard, inventory, run, findings and comparison traces; route-content-ready time, LCP/interaction measures, request count/bytes, API p50/p95, SQL plans/buffers, pool wait, worker memory and queue age. Use explicit host/network/browser conditions and synthetic 10k/100k/1m-item datasets with permission/history skew and 1/5/20-reader scenarios. These are proposed benchmark envelopes, not supported capacity claims. Record commit, image digests, data seed and limitations. Proposed profile format: JSON run manifest plus bounded NDJSON samples (initial cap 5,000 rows/20 MiB per run, seven-day private sample retention). Use route templates, query fingerprints and synthetic ordinal IDs; exclude cookies, tokens, raw URLs/query values, real paths and response bodies. Raw HAR/traces stay private/synthetic; publish only reviewed sanitised summaries. These limits are a future collection contract, not measurements already collected.

**C2 / P1 / S–M:** compress public hashed JS/CSS at one serving layer; add `Vary: Accept-Encoding`/ETag tests and preserve security headers, shell/runtime revalidation and missing-asset 404. Extend current route splitting; measure cold inventory/dashboard waterfalls and selective prefetch. Initial acceptance hypothesis: at least 30% less entry JS and substantial actual static transfer reduction without worsening key route-content-ready p95 by more than 5%. Adopt latency budgets only after baseline measurement; the private build experiment is not a runtime acceptance pass.

**C3 / P1 / M:** decouple unchanged dashboard insights from list paging/search/status, deduplicate identical in-flight reads, and centralise visibility/active-work polling with bounded backoff/jitter. Stop completed-work polling; avoid hidden-tab request loops. Preserve cancellation, authentication generation, loading/error/partial coverage and mutation safeguards. Request-count tests should prove list-filter changes no longer issue unrelated insight reads and concurrent subscribers do not multiply work.

**C4 / P2 / M:** add narrowly allowlisted, bounded in-memory query reuse only after A1 and explicit HTTP response policy. Cache keys include authenticated subject/client session generation, project, resource/query/filter/cursor, selected run set/snapshot, API/schema version and relevant authorization state. Browser `sessionGeneration` is not the server `session_version` and cannot detect remote role changes itself. Client reuse is previously delivered, read-only snapshot presentation with explicit age/staleness; it cannot substitute for a fresh audited read or authorize an action. Define maximum age/size, mutation invalidation, logout/project-switch clearing and denied-response eviction. Every server 304/derived-cache path must perform current credential/role/scope validation and required per-intent audit before return; validate any new 304 client/error contract. Cached roles never grant permission. Evaluate an established query library only if removing duplicate requests does not suffice; avoid two overlapping cache frameworks.

**C5 / P2 / M–L:** profile PostgreSQL query counts, correlated count subplans, large aggregate decoding and trigram/search/index selectivity under the baseline. Add targeted indexes/materializations only where plans and before/after latency justify write/storage cost. Preserve unknown counts, keyset/cursor semantics, retention protections and bounded fallbacks. Avoid caching dynamic broad inventory counts indefinitely.

Cache exclusions: session/token/IAM authorization state, mutation replies, raw artifacts, audit/evidence reads whose admission or audit must occur per request, and report/export/download bodies. Never introduce a shared reverse-proxy cache for authenticated API data. An application-memory cache needs its own security/lifetime contract; it does not promise revocation of bytes already delivered. Roll out each optimisation behind a reversible setting, compare identical datasets, and disable cache/prefetch/compression independently if errors, stale identity or tail latency regress.

## Workstream D — reduce maintenance and testing debt

**D1 / P2 / L, incremental:** extract cohesive worker modules for ingest/framing, durable claims/checkpoints, comparison batches and finding evaluation; keep the same process/queue/storage ownership. Extract API inventory listing/query/export/saved-view services and UI inventory/run view state into bounded components/hooks. Preserve public routes/schema, versioned comparison algorithms, resumes and evidence semantics. Run component and native PostgreSQL contracts after each vertical extraction; avoid a cross-cutting rewrite.

**D2 / P2 / S–M:** give built-in policy metadata one explicit catalogue/version contract. API and worker copies currently match all seven policies; this is drift prevention, not a current mismatch. Use a reviewed packaging/generation approach compatible with isolated Docker build contexts, rather than widening contexts to copy unrelated files/secrets. Keep malformed payload and concurrency regressions as executable contracts, and give new schema/API changes compatibility notes.

**D3 / P2 / M:** align build/runtime/type tooling and modernise Vite configuration deliberately, document the support matrix, maintain dependency/license inventories, and add maintainable CI artifacts for browser/SQL/security results. Cache build dependencies where safe while keeping release image freshness and immutable artifact checks. More tests or more source files alone are not quality targets.

## Workstream E — complete the analyst and operator features

**E1 / P1 product value / L:** notifications first. Persist outbox events atomically with finding/source transitions; delivery failure must not undo those transitions. Add a bounded periodic transition producer with durable deduplication for overdue sources and approaching risk expiry: source staleness is currently computed on read, so mutation events alone miss clock-driven transitions. Page eligible records, record transition/deadline revisions and prevent repeated notifications for an unchanged condition; this does not schedule collectors. Project-admin destinations, minimal payloads/links, protected credentials, per-event/destination deduplication, retry budgets/backoff, rate limits, delivery/dead-letter history and reviewed redrive. Webhooks need bounded requests, refusal of redirects, approved destination/DNS policy and deterministic network tests; internal destinations require explicit operator policy. Test lost acknowledgement, duplicate delivery, disabled targets, secret rotation and revocation without actual email/webhook recipients.

**E2 / P2 / L:** project teams, saved queues and SLAs on existing findings. Team assignment does not grant project access. Define UTC due times/business-calendar scope, escalation deduplication and accepted-risk interactions; retain revision conflicts, atomic bounded bulk actions and audit. Depend on E1 for reliable escalations, not a second notification mechanism.

**E3 / P2 / L:** bounded configuration of current built-in policies. Project-admin revision checks, allowed thresholds/severity/enablement, a bounded retained-evidence preview and immutable applied versions. Historical findings keep the policy/configuration that produced them; rollback is a new revision. Test conflicts, incomplete-preview coverage and policy changes during a run. Free-form executable policy code is outside this slice.

**E4 / P2 / L:** operator lifecycle workflows on the existing retention/reconciliation tools. Add plan/run/result history, stale-backup/failure alerts, explicit schedules and apply-time guards. Coordinate Postgres/artifact/Redis backups; first restore acceptance uses a new disposable target and checks hashes, references, sequences and resumed work. Record measured RPO/RTO, not a guarantee. Keep destructive scheduling under an explicit operator policy; no arbitrary shell or database-restore endpoint exposed through the UI.

**E5 / P2 later / L+uncertain:** provider identity/group snapshots. Review new provider permissions and a versioned artifact/API contract before implementation. Store stable provider/issuer identities, snapshot time, completeness/expiry and bounded nested/cyclic edges. Test stale/partial/conflicting snapshots and cross-project/provider identities. Never infer group membership or effective access from matching names or AI-generated explanations. This is a separate capability programme, not an embellishment to an existing permission cell.

## Workstream F — optional local AI with a useful first workflow

**Recommended first feature:** “Explain this finding / what changed?” on a finding or completed comparison, producing a short, cited brief from the bounded evidence the user can already inspect. Preserve unknown/partial evidence and server-owned counts, severity and access conclusions. Follow with natural-language suggestions for the existing query DSL only after explicit user review and normal parser/authorization checks. Keep semantic search/vector indexing as a later decision, not a prerequisite.

```mermaid
flowchart LR
  U[Authorized project request] --> A[Fresh authorization and bounded snapshot]
  A --> J[Project-scoped brief job]
  J --> W[Separate bounded AI worker]
  W --> M[Isolated local model runtime]
  M --> V[Schema and citation validation]
  V --> R[Reauthorize and render cited draft]
```

**F1 / P2 exploratory / M:** evaluate a small model on synthetic goldens before integrating. Shortlist official [Qwen3.5-4B](https://huggingface.co/Qwen/Qwen3.5-4B) and [9B](https://huggingface.co/Qwen/Qwen3.5-9B) weights (model cards list Apache-2.0), subject to exact runtime/weight/quantisation licence, provenance and digest checks. CPU-first and GPU-assisted are evaluation configurations, not validated minimum hardware; the target machine is unknown. Benchmark peak RAM/VRAM, cold load, first-token/completion time and effect on ingest/API responsiveness. Pin the evaluated artifacts; do not select a model merely because it is newest or largest.

**F2 / P2 / L:** prefer an optional local inference service rather than embedding model dependencies in the Python 3.15 API. Ollama provides [JSON-schema output](https://docs.ollama.com/capabilities/structured-outputs); [llama.cpp server](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) is a practical alternative for operators managing quantised weights directly. Keep one adapter initially. Structured output constrains shape, not factual accuracy.

**F3 / required boundaries:** off by default; dedicated internal network, no public model port, no DB/artifact/Docker-socket access by the runtime, no arbitrary model tools/SQL/shell/web fetch, and no credentials in prompts. Pre-stage approved weights separately. For Ollama disable cloud features with `OLLAMA_NO_CLOUD=1` **and** enforce network egress denial; [local operation alone does not disable every cloud capability](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features). Use stateless jobs and disable persistent prompt/conversation caches where supported—current MLX runtimes can persist KV state, so “local” does not mean “not retained.” Other backends require their own verified cache controls.

**F4 / integration contract:** snapshot/minimise evidence and close the database transaction before inference; never hold a report snapshot or API thread waiting for generation. Use a separate bounded worker process so inference cannot monopolise ingest. Start with one admitted generation, a small queue, capped prompt/context/output bytes/tokens, deadlines/cancellation and a service-unavailable path. Actors/endpoints/models are server-controlled; capture non-secret actor/session references, recheck authorization before work/result release, and retain every normal audit/admission check. Sensitive names/paths are untrusted text, not instructions. Render validated structured text; build citation URLs from authorized server IDs, not model URLs/HTML. Retention covers queued/in-flight job snapshots and prompts, result rows/files and worker/runtime caches. Source/project deletion or retention must cancel/purge queued work, abort in-flight generation and deny late result release; test deletion while queued and while generating. Bound runtime-state retention and document that cancelling a request does not prove memory zeroisation or retract previously delivered bytes. No implicit training or prompt logging.

**F5 / acceptance:** a labelled 50–100-case synthetic evaluation with complete, incomplete, conflicting, stale, deleted and hostile-text evidence. Require zero unauthorized retrieval, invalid citation acceptance or executable output in the test corpus, explicit abstention on missing authority, validated limits and safe timeout/OOM/cancellation. Independently review factual faithfulness; model self-confidence is not a calibrated security signal. Compare analyst usefulness/time against deterministic reports. Select explicit hardware-specific latency/memory budgets after the spike, and reject integration if API/ingest service objectives regress. Model outputs remain drafts and cannot change IAM, findings, policies, collection scope or retention automatically.

Local AI can be useful here, but it does not replace deterministic permission analysis, authorization, notifications or operational reliability. The first deliverable should be a narrow evidence brief with citations rather than an unrestricted chatbot or an autonomous operator.

## Delivery order and release gates

| Milestone | Work | Prerequisite / exit |
|---|---|---|
| 1 — close current exposure | A1/A2, private reporting/access decisions, fresh audit inventory | Session-boundary regressions and dependency/service decisions reviewed; no suppressed failures. |
| 2 — establish evidence | B1–B3 and C1; design C4 response/cache policy | Recorded synthetic actor/data matrix, browser/SQL baseline and stop/exit criteria. |
| 3 — measurable speed | C2/C3, then measured C5; D extractions alongside covered boundaries | Actual transfer/request reductions and route/SQL comparisons with no identity/audit/coverage regressions. |
| 4 — new workflow value | E1 first, then E2/E3; E4 operator lifecycle | End-to-end retry/conflict/authorization/recovery evidence and useful UI failure states. |
| Parallel bounded experiment | F1 after the foundation; F2–F5 only on successful evaluation | Approved hardware/artifacts, useful grounded briefs, isolation/retention gates; optional feature remains removable. |
| Later separate capability | E5 and larger provider/native recovery work | Provider permissions, schema/compatibility decisions and real authorised platform evidence. |

Before each substantive merge, review the actual final revision independently, run affected component/native database regressions plus ingest/production-style smokes, and publish/verify one coherent image set through existing CI/CD. Keep functional/security fixes, dependency batches, performance changes, refactors and features in coherent increments. A measured optimisation can roll back independently; destructive migrations and backup restores need their own rehearsed operator procedure. Close or explicitly decide residual risks; do not translate a filtered scan, a mocked provider, or a unit-test total into an all-stack/native-platform clearance.

Assessment evidence and exact command/log hashes are retained locally under `/tmp/share-sentinel-assessment-20261220` and summarised in the [engineering evidence record](../engineering/evidence/2026-12-20-assessment.json). Unknowns: current published-image rescan, Windows-only dependency refresh/live WAM and vendor authentication, browser/SQL latency and production scale, target AI hardware/model quality, intended-deployment restore/TLS, and broader campaign outcomes. No future feature, upgrade or campaign described here is represented as already implemented.
