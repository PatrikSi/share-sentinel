# ADR 0013: Explain retained coverage history and export bounded evidence snapshots

- Status: Accepted
- Date: 2026-09-19

## Context

An inventory count can fall because access changed, a target stopped responding, a collection was incomplete, or the assessment scope changed. The latest source-health card and individual comparisons do not give an analyst enough chronological context to distinguish these cases. Analysts also need a portable record of the evidence and limitations behind a finding or comparison.

Existing Postgres rows already hold source-linked runs, collection context, artifact provenance, materialized comparisons, finding occurrences, and analyst actions. Run retention deliberately removes some of that history. Reconstructing missing observations or treating current source settings as historical facts would create false certainty.

## Decision

Expose a paginated **retained collection history** for each source. Read per-run coverage from the run's stored context, with independently labeled structural, content, and permission evidence. Show inventory and diagnostic counts alongside that context. Run creation time is labeled as creation time; it is not a substitute for an unavailable collection timestamp. Source association and retention bound the visible history.

Reuse one bounded coverage projection in history, comparison context, and reports. Select summary count fields without loading inventory aggregates. Unknown values remain null or unknown. Comparison count deltas describe observed inventory only; published change rows and the stored comparison compatibility contract govern structural, access, and content conclusions. Legacy algorithms and unavailable snapshots remain explicit.

Keep the workflow connected: source history lets an authorized operator choose baseline/current runs, open a materialized comparison, inspect resource and item field differences, and pivot to evidence in the correct run. Comparison computation stays in the existing worker; history does not add another diff algorithm or make new effective-access claims.

Generate finding and comparison reports on demand in JSON and self-contained printable HTML. Each request captures its own coherent database snapshot with a report identifier and generation time. Reports include provenance, interpretation limits, and explicit inclusion/omission metadata. They are bounded evidence reports, not complete inventory exports, retained report jobs, cryptographic attestations, or live resource checks.

The report service opens a separate read-only repeatable-read transaction before evidence queries and checks project authorization inside that snapshot. It admits data before decoding potentially large JSON, limits rows and output bytes, and exposes truncation or unavailable sections. HTML escapes evidence values and includes no scripts or remote resources. An audit event records successful generation before bytes are returned; it does not claim the client received or saved the file.

## Responsibilities and flow

- Postgres remains the authority for retained runs, published comparisons, finding evidence, and lifecycle events.
- API coverage services project bounded historical facts; API report services capture and render authorized evidence.
- The worker continues to own comparison and finding computation. Collector behavior and artifact contracts are unchanged.
- The UI coordinates history, baseline selection, comparisons, scoped evidence pivots, and report downloads. It never assembles reports from whichever rows happen to be loaded in the browser.
- Deployment uses the existing API, Postgres, and shared admission controls. No new service, report store, migration, or scheduler is required.

## Alternatives considered

1. **A new durable observation/tombstone table.** This could preserve selected history after run deletion, but changes retention and privacy guarantees and needs worker/backfill coordination. Retained runs are sufficient for the present workflow; missing history is disclosed.
2. **A single coverage percentage.** Hosts, service endpoints, SharePoint sites, files, and permission evidence have different denominators. A scalar percentage would hide the reason evidence became less comparable. Recorded dimensions and reasons are more useful.
3. **Background report jobs and permanent bundles.** These help complete exports at very large scale, but add report storage, retries, cleanup, and download-authorization lifecycles. Bounded synchronous snapshots meet the evidence-sharing need while keeping large dataset exploration paginated.
4. **Client-side report assembly or live streaming from ordinary request transactions.** Loaded browser pages are incomplete, and mutable finding state can change between database reads. A separate coherent snapshot with explicit bounds is the chosen contract.

## Failure and recovery contract

| Condition | Behavior |
| --- | --- |
| Missing, failed, partial, or active run evidence | Keep status and coverage uncertainty visible; never substitute zero or declare a confirmed removal. |
| Run/comparison deleted by retention | Return unavailable/not found as appropriate; explain that history covers retained evidence. |
| Query, admission, or dependency failure | Return a bounded error; UI offers retry without showing previous data as a new confirmed result. |
| Legacy or oversized evidence | Preserve an explicit unavailable/omitted explanation, or reject generation when core evidence cannot be safely represented. |
| Report row limit reached | Include deterministic bounded evidence and a manifest explaining omitted rows. |
| Authorization fails | Deny the history/report operation; exporting does not bypass project membership or token scopes. |
| Generation or audit fails | Do not return a successful report response. Retrying generates a new report snapshot. |
| Download outcome is ambiguous | The user may retry a read; the audit claim remains generation, not delivery. |

## Consequences

The analyst can distinguish less observed inventory from a supported change, inspect the exact comparison pair, and share an evidence snapshot with its qualifications intact. Existing retained data benefits without a backfill.

History is not a complete record of every attempted collection. Scope or assessed-identity changes can create another source. Count aggregation and report generation consume database capacity within explicit bounds; they do not remove the need for retention and operational monitoring. Independently generated HTML and JSON downloads may capture different finding revisions. Downloaded reports contain sensitive infrastructure and identity evidence and follow the operator's export-handling policy.

## Validation

Verify pagination and project isolation, missing and partial context, negative count deltas, legacy algorithms, scoped evidence links, stale UI requests, report authorization and byte/row bounds, HTML escaping, snapshot consistency, generation auditing, and dependency failure. Exercise SQL behavior against PostgreSQL with synthetic data in addition to component tests. Review API, evidence semantics, resilience, and UX independently after implementation.
