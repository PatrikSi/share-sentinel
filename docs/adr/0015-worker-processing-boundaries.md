# ADR 0015: Separate worker processing boundaries from coordination

- Status: Accepted; implementation independently reviewed and replayed on native Linux
- Date: 2026-12-20

## Context

The worker coordinator accumulated artifact readers, comparison SQL, recovery claims, retry rules and process bookkeeping in one module. These responsibilities have different inputs and failure boundaries. Extracting them must preserve existing persisted work and the source of authority for each decision.

## Decision and ownership

Keep the existing worker process and Postgres/Redis/filesystem deployment. Introduce three internal modules:

| Owner | Responsibility | Explicit dependencies |
| --- | --- | --- |
| `artifact_ingest.py` | Safe artifact opening, stored-byte integrity, bounded gzip/NDJSON framing and compact JSON streaming | Storage root, immutable size/ratio limits, stream/record/time adapters and graceful-shutdown exception |
| `comparison_batches.py` | Bounded resource/item candidate queries and materialization | Caller-owned connection, comparison/run/resource IDs, cursors, limits and compatibility flags |
| `durable_work.py` | Recovery claims, progress parsing, retry bounds, stream group/reclaim operations and commit/checkpoint ordering | Immutable claim/retry/stream settings, connection/audit/checkpoint callbacks and queue client |
| `main.py` | Configuration and client construction, job orchestration, signal/liveness state, normalization and transactional phase sequencing | The modules above and existing monitoring/policy services |

The modules do not import the coordinator or read its globals. `main.py` supplies current configuration and callbacks through explicit arguments and small frozen runtime records. Compatibility entry points remain available from `main.py`; this preserves existing callers and intentional test seams without copying the algorithms.

Postgres remains authoritative for accepted work, progress, policy snapshots and results. The caller still owns each transaction. Comparison SQL never commits internally. The checkpoint helper commits before advancing the watchdog. Redis Streams remain a delivery accelerator: the existing acknowledgement rule is unchanged, and only a `busy` result retains the delivered pending message. Other results rely on their persisted state and existing database recovery rules.

No artifact schema, queue/group name, comparison algorithm version, SQL selection rule, database migration, API contract or dependency is introduced by this extraction. Verified artifact streams retain integrity-failure precedence and preserve graceful-shutdown checkpoints.

## Verification and limits

The native PostgreSQL corpus exercises bounded resource/item pages, durable cursor reload, duplicate replay, tombstone exclusion, moves, renames, metadata and permission changes, and indeterminate evidence. Selected result rows and summaries are compared before and after each extraction. Redis tests own a new UUID stream, reclaim twelve pending entries in bounded pages and acknowledge only after an eligible result.

A separate process-recovery fixture runs the real comparison coordinator, pauses after a committed resource or item checkpoint, kills only that owned child, and resumes in a new process. It checks retained rows, counts, the original policy snapshot, one completion audit and unchanged results after duplicate dispatch. This is a small synthetic recovery proof, not a production throughput or availability measurement. Linux execution does not establish native Windows collector behavior or live provider correctness.

The native fixtures require disposable databases/Redis and the reviewed API+worker development dependencies because they create the actual API model metadata. Ordinary worker-only tests skip these opt-in cases when their explicit test URLs are absent.

## Alternatives and consequences

Keeping every helper in the coordinator avoids an initial code move but leaves transaction ownership and parsing limits difficult to review independently. A new service, generic plugin registry or implicit global proxy would add failure and configuration paths without solving an observed requirement. Explicit in-process modules retain the existing failure domain and make those boundaries inspectable.

The coordinator remains substantial. Domain normalization, monitoring orchestration and lifecycle state stay with their existing owners; this decision does not claim that every possible worker responsibility has been extracted.

## Migration and reversal

Roll out the worker through the existing image/restart procedure after the final independent gate. Persisted progress and queue payloads need no conversion. Reverting this extraction restores the previous worker implementation against the same schema and algorithm version; it does not reverse unrelated schema or product changes. Keep ordinary duplicate-execution/advisory-lock protections during any replacement.
