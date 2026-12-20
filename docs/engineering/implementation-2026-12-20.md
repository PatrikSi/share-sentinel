# Implementation programme — 2026-12-20

Approved scope: implement the [December 20 improvement plan](../reviews/2026-12-20-next-improvement-plan.md) in depth. Team/SLA features (E2) and all local AI (F) are explicitly deferred by the user. Source baseline `fd732cb`; existing application baseline `524304d`. Commit identity: `Patrik <patrik@local>`. Existing deployments and `.env` are outside the disposable validation environment.

This is the live completion ledger. `pending` and `in progress` are not completion claims. Implementation proceeds in coherent tested increments with independent final-revision review. No push, release tag or production deployment is part of this instruction unless separately authorised.

| Unit | Scope | Status / evidence |
|---|---|---|
| A1 | Report freshness and bounded auth invariants; remove unused vulnerable dependency | In progress: API and supply-chain owners |
| A2 | Service/runtime patches, digest updates and persistence compatibility | In progress: supply-chain owner |
| A3 | Reproducible dependency locks, audit/tool/cache keys, scheduled advisory checks | In progress: supply-chain owner |
| A4 | Compatible runtime/framework maintenance and explicit major-upgrade decisions | In progress: supply-chain/UI owners |
| A5 | Password-library compatibility and Windows collector support validation | In progress: supply-chain owner |
| B1–B3 | Actor/project/scope matrix, ordered races, hostile-input and local-IdP tests | In progress: API owner; programme integration follows |
| B4 | Isolated dependency-failure, interrupted work and restore validation | Pending |
| C1 | Browser/SQL/concurrency baseline and bounded sanitised profile artifacts | Pending |
| C2–C4 | Static compression, route splitting, request/poll orchestration and scoped memory reuse | In progress: UI owner, API response policy coordinated |
| C5 | Measured SQL/aggregate/search improvements | Pending |
| D1 | Cohesive worker/API/UI module extraction with preserved contracts | In progress: UI extraction; backend pending |
| D2 | Shared verified policy catalogue/version contract | Pending |
| D3 | Tooling, support matrix, evidence and build maintenance | In progress with A/C |
| E1 | Durable notifications, clock-driven transitions, destinations/delivery UI | Pending |
| E3 | Revisioned project policy settings, bounded preview, history/rollback UI | Pending |
| E4 | Operator retention/backup/restore scheduling, status/history and recovery | Pending |
| E5 | Provider identity/group snapshots, bounded evidence and conservative explanations | Pending |
| E2 | Team queues and SLAs | Deferred explicitly by user |
| F | Local AI | Deferred explicitly by user |

Ownership initially: API report/auth files and regression tests; supply-chain requirements/Python images/CI and digest pins; UI source/build/static performance. Lead owns programme integration, feature architecture, migrations/model registration, worker boundaries, operator tools and this ledger. Ownership is reassigned explicitly between increments to avoid concurrent edits.

Validation uses synthetic identities/data, local mock services and uniquely named disposable resources. The shared implementation PostgreSQL container publishes only a random loopback port and uses separate databases/schemas for test owners. Real Windows WAM, Microsoft Graph/SMB/NFS and intended production topology are not simulated into passes; unavailable vendor/native evidence remains a recorded limit.
