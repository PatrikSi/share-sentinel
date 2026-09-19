# Coverage history and evidence report review

Review scope: retained source history, comparison coverage and field differences, item evidence pivots, finding/comparison report generation, related authorization, retention, admission, audit, and UI recovery paths. This is a review of the new workflows and their integration points, not a security certification of the entire application.

## Independent review and decisions

Implementation was divided among coverage API, reports, and UI agents. The coverage author reviewed report security/resilience and UI data semantics; the report author independently reviewed history/coverage. The UI author reviewed the independently implemented source picker and Changes navigation. The lead reviewed all integration boundaries and exercised PostgreSQL behavior with synthetic evidence. Reviewers challenged one another's proposals before changes were accepted.

- Retained source-linked runs were chosen over a new permanent history store. This preserves existing retention policy; missing attempts and deleted evidence are disclosed.
- Independent coverage dimensions were chosen over a percentage with incompatible provider denominators.
- A full-width source history and explicit baseline/current selection were chosen over crowding source configuration with another timeline.
- Server-generated bounded snapshots were chosen over browser-page exports. Synchronous JSON/printable HTML avoids a new report storage and job lifecycle; report bounds remain explicit.
- Stored worker compatibility remains authoritative. Presentation code does not compute a second diff or turn lower counts into access revocations.

## Findings addressed

| Finding | Consequence | Resolution |
| --- | --- | --- |
| Legacy comparison flags could still receive affirmative report/item-history wording | Historical evidence could look authoritative | Gate current interpretation on algorithm authority; preserve legacy warnings. |
| Missing run references after retention could appear as an empty, complete provenance section | Analyst could miss lost evidence | Disclose unavailable occurrence provenance and mark report completeness partial. |
| Authentication transaction remained open while report snapshot acquired another connection | A one-connection pool could never generate reports | Release the request read transaction before snapshot acquisition; audit in a subsequent transaction. |
| Token project roles/scopes were cached from request authentication | Snapshot authorization claim was too broad | Recheck user, membership, token validity, role, and scopes at snapshot acquisition. |
| Supporting provenance was loaded before considering the remaining report budget | Large histories could consume avoidable memory or fail late | Batch bounded projections and charge admitted provenance against the shared budget. |
| HTML was initially only structured JSON | Evidence was portable but difficult to review | Add analyst-readable assessment facts and interpretation before evidence appendices. |
| Item snapshots lacked exact parent/run context | Evidence pivots could broaden to unrelated inventory | Enrich only the current result page with project-authorized comparison parent/side identifiers. |
| Actual worker resource snapshots omit run identifiers | API consumers depended on reconstructing comparison-side context for exact evidence links | Attach authoritative side/run/resource IDs at read time; verify with actual PostgreSQL rows. |
| Exact item links used JSON escaping for a different query grammar | Quotes and backslashes could break the intended filter | Use the inventory query literal contract and test round trips and unsupported values. |
| Pending or failed item queries could leave previous interpretation visible | Stale results could look current | Tie evidence and authority banners to the current confirmed query. |
| Parent/child URL writes raced during resource-to-item navigation | Selected resource scope could disappear | Make committed comparison filters URL-owned and apply the drilldown as one update. |
| Selecting a history pair downloaded entire run summaries | Large legacy aggregates could burden a small selection action | Add a source-scoped scalar run-reference route. |
| Late comparison-creation responses could navigate after the user left history | A completed background request could interrupt another investigation | Guard completion by mounted request context; preserve idempotent comparison identity. |
| Cross-origin download metadata was not exposed | Valid reports could fail client validation | Expose report ID, schema, and truncation headers through CORS. |

## Evidence boundaries checked

History uses stable keyset pagination, a bounded page, project/source scoping, and scalar count/context projections. Unknown and provisional values do not become zero. SQL admission measures expanded JSON bytes before client decoding. Reports select deterministically, limit rows/bytes/time/concurrency, use read-only repeatable-read snapshots, and audit generation before returning protected attachments. HTML escapes imported values and includes a standalone content-security policy with no scripts or external assets. Private audit request/token fields, artifact storage paths, and collector commands are excluded.

UI review covers source selection, URL context, viewer/operator roles, invalid/deleted selections, stale requests, meaningful empty states, exact evidence links, unavailable coverage, report identity validation, and recovery after failures. Existing keyboard-accessible native controls, bounded tables, and responsive comparison layouts are reused.

## Validation and remaining limits

- API suite with the new PostgreSQL integration enabled: **708 passed, 5 unrelated optional integration checks skipped**. Existing `crypt` and Argon2 dependency deprecation warnings remain.
- The six PostgreSQL checks cover retained history and observed deltas, concurrent lifecycle updates during repeatable-read report generation, compressed oversized JSON admission, exact resource/item evidence pivots, retention, and report generation/auditing with a one-connection pool. Their isolated schema is removed after each suite run.
- Independent report/history focused suites: **51 passed**. Item pivot unit tests cover missing sides/parents and snapshot immutability.
- UI suite: **114 tests passed across 22 files**, including source selection/roles/failures, exact query escaping, stale/legacy evidence, URL navigation, resource-to-item scope, report headers/download errors, and cancellation.
- API Ruff, UI TypeScript checks, production UI build, and Git whitespace checks passed. CI and release workflows now run the new PostgreSQL integration suite.

Retention prevents an all-time history guarantee. Reports are bounded excerpts, not signed attestations or complete artifact exports. Each format request has its own snapshot and report ID. Authorization is checked at request/snapshot boundaries; revocation after a snapshot begins does not retroactively invalidate bytes already generated. A generation audit does not prove client delivery. The current UI uses browser printing for PDF output.

No live collection or production-data tests are part of this review. UI behavior is exercised through DOM tests and a production build; a browser-rendered visual/print smoke test remains an operator check. SQL validation uses isolated PostgreSQL 16 with synthetic rows. Query and admission bounds are checked, but these checks are not a sustained production-capacity benchmark.
