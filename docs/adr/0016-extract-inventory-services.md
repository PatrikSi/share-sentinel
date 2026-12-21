# ADR 0016: Give inventory selection, listings, shared views and exports explicit service owners

- Status: Accepted
- Date: 2026-12-20
- Scope: approved improvement programme D1, API inventory extraction

## Context

The inventory router combines HTTP validation, SQL selection, aggregate coverage, saved-view storage and a leased CSV stream. Those operations already have contracts for project isolation, optimistic revisions, bounded legacy JSON, per-read audit, revocation between export batches and cancellation-safe release. C5 also supplies a reversible item-search branch and native query-equivalence/query-count checks. Moving code must preserve those contracts.

## Decision

Keep the existing API process, PostgreSQL transactions, Redis admission namespace, public routes, input schemas and response formats. Introduce four cohesive service modules:

- `inventory_queries` owns project/run selection, provider inference, DSL-to-SQL predicates and CSV selection. The existing `inventory_query` parser continues to own grammar, and `inventory_search` continues to own the C5 branch planner.
- `inventory_listing` owns item/resource/endpoint pages and aggregate statistics/extensions, including bounded fallback and explicit incomplete coverage.
- `inventory_saved_views` owns bounded definition admission, shared-view cardinality, revisions, final mutation authorization and audit/commit.
- `inventory_export` owns bounded CSV batches, high-watermark live selection, current authorization for later batches, terminal audit, streaming cancellation and response-owned lease renewal/release.

The router remains the composition root. It validates transport parameters, declares authentication/session/scope dependencies and constructs explicit, immutable runtime adapters for settings, permission checks, session creation, audit, rate limiting and admission. Services do not import routers, look up router modules or copy mutable module globals. Per-operation limits belong to the runtime instance. Existing router helper names and test callbacks remain available through aliases or thin adapters; this is compatibility support rather than a second business implementation.

Authorization remains server-side. The shared-view service retains its post-wait actor admission before commit. Export batches retain new-session credential/scope/membership checks. The export response owns cleanup even when response-start fails or a client disconnects before body iteration. Lease loss keeps the response incomplete and records a failed outcome; no new success completion or retry policy is introduced.

This changes no stored schema or versioned evidence meaning. Exports remain high-watermark-bounded live reads, rather than database snapshots. Aggregate fallback and quarantined legacy definitions keep their existing limits. No response cache or new network dependency is introduced.

Independent review also closed inherited export/admission gaps: the acquired lease now owns every subsequent attribution/setup failure, and both initial and later CSV batches obey the runtime chunk budget. Aggregate scope admission now sums serialized JSON text bytes in PostgreSQL before loading complete summaries. `coverage.scope_summary_bytes` intentionally reports that serialized-byte estimate rather than compressed storage size; a compressible scope can therefore become unavailable under the existing byte cap. Counts remain unknown and coverage explains the rejection, rather than hydrating a larger payload. Database statement deadlines still bound admission work; this is not a bound on PostgreSQL's own decompression memory.

## Alternatives and consequences

Keeping all behavior in the router preserves one file but leaves unrelated lifecycle and query responsibilities coupled. A cross-cutting rewrite or a new service process would add migration and operational risks without serving this extraction. Pure forwarding modules with router imports or global hydration would hide dependencies and allow one request/test runtime to affect another.

Explicit runtime adapters add a small composition layer and preserve established test seams. Runtime-independence tests, three-tab native exports, existing native query/count/cursor contracts, saved-definition migration/revocation cases and streaming/lease/cancellation tests check the relevant boundaries. Route/OpenAPI equivalence and final independent review remain integration gates; extraction itself makes no latency or production-recovery claim.

Roll back the extraction as one source increment if a compatibility regression appears. No data migration, queue reassignment, stored-view rewrite or artifact conversion is needed. Worker extraction and UI view-state extraction remain separate D1 increments with their own review and gates.
