# Implementation programme — 2026-12-20

Approved scope: implement the [December 20 improvement plan](../reviews/2026-12-20-next-improvement-plan.md) in depth. Team/SLA features (E2) and all local AI (F) are explicitly deferred by the user. Source baseline `fd732cb`; existing application baseline `524304d`. Commit identity: `Patrik <patrik@local>`. Existing deployments and `.env` are outside the disposable validation environment.

This is the live completion ledger. `pending` and `in progress` are not completion claims. Implementation proceeds in coherent tested increments with independent final-revision review. No push, release tag or production deployment is part of this instruction unless separately authorised.

| Unit | Scope | Status / evidence |
|---|---|---|
| A1 | Report freshness and bounded auth invariants; remove unused vulnerable dependency | Verified in scope: f8481f5 report/response policy and 3255f4d unused-dependency removal; focused independent reviews complete |
| A2 | Service/runtime patches, digest updates and persistence compatibility | Verified in scope: 3255f4d native Linux locks/builds/audits; native Windows/live WAM and intended deployment remain limits |
| A3 | Reproducible dependency locks, audit/tool/cache keys, scheduled advisory checks | Verified in scope: 3255f4d native Linux locks/builds/audits; native Windows/live WAM and intended deployment remain limits |
| A4 | Compatible runtime/framework maintenance and explicit major-upgrade decisions | Python maintenance committed3255f4d; UI React19/Tailwind4/currenttooling migrated with234tests and independentfinalreview; retained client/framework decisions documented |
| A5 | Password-library compatibility and Windows collector support validation | Hash compatibility verified in 3255f4d; Windows3.15 candidate CI added, no local Windows/WAM pass |
| B1–B3 | Actor/project/scope matrix, ordered races, hostile-input and local-IdP tests | Verified native scope: 45 reviewed paths, separate 1,077-case baseline-worker replay plus 77-case fixture delta; exact staged complete API suite 2,081 passed/no skips. CI integration and B4/final-image gates remain separate |
| B4 | Isolated dependency-failure, interrupted work and restore validation | In progress: reviewed service/SMTP foundation plus eight native process/retention/unlink/fixture-cleanup cases, actual same-major persistence and fresh-target restore. Actual two-phase comparison SIGKILL/resume verified; final merged-worker/image gates remain |
| C1 | Browser/SQL/concurrency baseline and bounded sanitised profile artifacts | In progress: reviewed reproducible three-engine profiler;648-row three-image cohort, independent25units/36-row browser smoke and deadline negative. Guarded10k/100k/1m SQL evidence retained; final integrated browser repeat, dense skew/worker measurements remain |
| C2–C4 | Static compression, route splitting, request/poll orchestration and scoped memory reuse | Verified in scope:234exactNode tests, independent51-path review, actualNginx/static+browserfixture evidence; finalcross-feature latency gates follow |
| C5 | Measured SQL/aggregate/search improvements | Verified query slice: independent52native contracts,1179coherentAPI no skips, actual702samplefinalharness and3historical2106samplecomparisons; targeted index costs/rollback disclosed; exact-staged1179API no skips also pass; broader C1skew remains pending |
| D1 | Cohesive worker/API/UI module extraction with preserved contracts | In progress: reviewed worker policy/evaluation plus artifact/comparison/durable-claim modules;457 independent worker/no skips including six actual native cases. API/UI deeper extractions and final coherent gates remain |
| D2 | Shared verified policy catalogue/version contract | Backend committed7f7b6da: shared versioned catalogue, verifiedbuild-context copies and firstclaim provenance |
| D3 | Tooling, support matrix, evidence and build maintenance | In progress with A/C |
| E1 | Durable notifications, clock-driven transitions, destinations/delivery UI | Backend c20e7fe plus UI complete in scope:260tests/43files, independent13-source review/denial replay and final26tests;3browserengines/syntheticflows/axe; real-backend end-to-end gate remains pending |
| E3 | Revisioned project policy settings, bounded preview, history/rollback UI | Backend `7f7b6da` plus reviewed policy/provenance UI: independent 292 tests/48 files, exact Node typecheck/build, three browser engines/14 axe scans and final 21 source/image hashes; final real-backend feature integration remains pending |
| E4 | Operator retention/backup/restore scheduling, status/history and recovery | Verified in scope:95focused/native, independent final-fix review/replay and exact-staged1127API tests(no skips), actual TTL/PEL restore; final merged-worker/evaluation recovery remains pending B4 |
| E5 | Provider identity/group snapshots, bounded evidence and conservative explanations | Collection/storage foundation reviewed: 56 native contracts, 451 worker, 544 collector/two platform skips; complete staged API 2,145/no skips. Read API independently reviewed:273 focused plus complete exact-staged2,362API/no skips; UI and final native/platform integration pending |
| E2 | Team queues and SLAs | Deferred explicitly by user |
| F | Local AI | Deferred explicitly by user |

Ownership initially: API report/auth files and regression tests; supply-chain requirements/Python images/CI and digest pins; UI source/build/static performance. Lead owns programme integration, feature architecture, migrations/model registration, worker boundaries, operator tools and this ledger. Ownership is reassigned explicitly between increments to avoid concurrent edits.

Validation uses synthetic identities/data, local mock services and uniquely named disposable resources. The shared implementation PostgreSQL container publishes only a random loopback port and uses separate databases/schemas for test owners. Real Windows WAM, Microsoft Graph/SMB/NFS and intended production topology are not simulated into passes; unavailable vendor/native evidence remains a recorded limit.
