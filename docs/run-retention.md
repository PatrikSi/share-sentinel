# Run-retention maintenance

Share Sentinel includes an operator-run, dry-run-first command for deleting old terminal scan runs in bounded batches. It does not choose a retention period for you. The optional [operator lifecycle runner](operator-lifecycle.md) adds explicit policy, expiring approvals and durable scheduled-job history around the same guarded command. Define the legal, investigation, backup, and recovery requirements for each deployment before applying it.

Run retention deletes normalized inventory and other run-owned materializations through database foreign keys. It is therefore a data-destruction workflow, not merely an artifact-storage cleanup.

## Safety contract

The command considers only `COMPLETE` and `FAILED` runs whose `created_at` is at or before the age cutoff. `PENDING_UPLOAD`, `UPLOADED`, and `INGESTING` runs are never eligible, even when they are old.

The following safeguards are mandatory and cannot be configured to zero:

- preserve the newest five terminal runs per project by default;
- preserve the newest two terminal runs per collection source by default;
- preserve the run named by `collection_sources.last_run_id`;
- preserve both runs underlying the comparison named by `collection_sources.last_comparison_id`;
- preserve a run that is the current `latest_run_id` of a non-resolved finding;
- preserve both runs underlying the current `latest_comparison_id` of a non-resolved finding;
- preserve runs used by a queued or running comparison;
- preserve a completed source run while its monitoring-finding evaluation is queued, retrying, or evaluating; and
- preserve both runs in a completed comparison while its finding evaluation is queued, retrying, or evaluating.

Resolved findings do not retain their old run or comparison forever. Historical finding-occurrence evidence remains in Postgres, while its nullable run/comparison link may become `NULL` when the referenced run or comparison ages out. This is intentional: a current non-resolved workflow is protected, but every historical occurrence is not an implicit indefinite inventory-retention policy.

Every destructive predicate is rechecked under a row lock immediately before deletion. The command also takes the same per-run PostgreSQL advisory lock used by API run mutations and workers, using the UUID integer modulo `2^63 - 1`. A busy run is skipped rather than waited on indefinitely. A database-wide session advisory lock permits only one retention command at a time.

Selection is deterministic: oldest `created_at`, then UUID. If a selected row changes status, project, age eligibility, preservation rank, source pointer, comparison state, or live-finding relationship before its turn, it is skipped with an explicit reason. Skipped rows are not replaced with additional candidates during that invocation; this keeps the reviewed batch upper bound stable.

## Dry run

The defaults are a 90-day minimum age, at most 100 deletions, five preserved project runs, and two preserved source runs:

```bash
docker compose exec -T api \
  python -m app.maintenance.prune_runs --json \
  > run-retention-dry-run.json
```

For a project-scoped, smaller first batch:

```bash
docker compose exec -T api \
  python -m app.maintenance.prune_runs \
  --project-id 11111111-1111-1111-1111-111111111111 \
  --min-age-days 180 \
  --max-delete 25 \
  --preserve-newest-per-project 10 \
  --preserve-newest-per-source 3 \
  --json \
  > run-retention-project-dry-run.json
```

The report includes the exact selected runs, the total eligible count at selection time, whether the list was truncated by `--max-delete`, counts grouped by protection reason, and a `plan_sha256` fingerprint. The fingerprint binds the exact ordered candidate set, project scope, age duration, batch limit, and both preservation counts. It deliberately does not bind the wall-clock cutoff, so the same duration can be re-evaluated immediately before apply. A dry run performs no deletion and writes no audit event. Treat it as a point-in-time plan; apply mode rebuilds the live plan and refuses to proceed if its fingerprint no longer matches the reviewed value.

Argument bounds are intentional:

- `--min-age-days`: 1 to 3650;
- `--max-delete`: 1 to 1000;
- each preserve count: 1 to 1000.

The age is measured from run creation because scan runs currently have no separate universal completion timestamp. Account for long-running or delayed uploads when selecting the policy; active states remain ineligible regardless.

## Apply a reviewed batch

Back up Postgres and artifact storage consistently, verify that the restore procedure works, and review the JSON candidate set. Copy `plan_sha256` from that fresh report and repeat every policy flag unchanged. Apply requires the destructive flag, the exact confirmation phrase, the reviewed fingerprint, and an explicit project scope. This example validates and loads the reviewed fingerprint with `jq`:

```bash
reviewed_plan_sha256=$(
  jq -er '.plan_sha256 | select(test("^[0-9a-f]{64}$"))' \
    run-retention-project-dry-run.json
)

docker compose exec -T api \
  python -m app.maintenance.prune_runs \
  --project-id 11111111-1111-1111-1111-111111111111 \
  --min-age-days 180 \
  --max-delete 25 \
  --preserve-newest-per-project 10 \
  --preserve-newest-per-source 3 \
  --apply \
  --confirm DELETE-ELIGIBLE-RUNS \
  --reviewed-plan-sha256 "$reviewed_plan_sha256" \
  --json \
  > run-retention-applied.json
```

The human-readable dry run prints a copyable follow-up command containing the exact policy, fingerprint, and scope. For automation, parse the fingerprint from the JSON report only after an operator or change-control system has reviewed its candidate list.

A global apply must replace `--project-id ...` with `--all-projects`. That flag is an explicit acknowledgement of the wider failure domain; omitting both scope flags makes global apply fail. Prefer measured project-scoped batches, especially on the first production run.

Do not reuse an old dry-run file as approval for a later unreviewed policy. Any change to the bounded policy or exact ordered candidate set makes the fingerprint mismatch and forces another review. Keep the applied report with the change record, then verify project inventory, current findings, source health, database free space, vacuum/WAL behavior, and artifact reconciliation.

## Transaction, audit, and recovery behavior

Apply mode writes a `RUN_RETENTION_BATCH_STARTED` audit event before deletion. Each run is then deleted in its own bounded transaction with a `RUN_RETENTION_DELETED` event in that same transaction. Every artifact attempt writes a separate `RUN_RETENTION_ARTIFACT_CLEANUP` event with its exact `deleted`, `missing`, `referenced`, `changed`, or `failed` outcome and a bounded error when applicable. The command finishes with `RUN_RETENTION_BATCH_COMPLETED`; an unexpected failure attempts to write `RUN_RETENTION_BATCH_FAILED`, while `SIGINT` or `SIGTERM` attempts to write `RUN_RETENTION_BATCH_INTERRUPTED`, without masking the original condition. Batch events include the reviewed plan fingerprint and bounded, hashed outcome summaries.

Per-run commits are deliberate. If run 12 fails or the process is interrupted after 11 successful deletions, the first 11 remain deleted and individually audited; the active transaction is rolled back and later candidates are not attempted. Rerunning a retention dry run is the database recovery path. It replans from authoritative state and does not repeat already committed run deletions. Also run artifact reconciliation in dry-run mode after any interrupted or failed apply, because an artifact belonging to an already committed deletion may not have reached its cleanup phase.

Database lock waits are capped at five seconds and each maintenance statement at ten minutes. A very large single run can still have substantial cascade, WAL, vacuum, and replica-lag cost. `--max-delete` bounds runs, not child rows or bytes. Start with a small project-scoped batch, measure it, and increase only while Postgres and replicas retain headroom.

Audit metadata includes the policy, counts, bounded ID samples, and hashes of the complete deleted/skipped ID sets. Artifact failures and duplicate-reference protections are also summarized. The command does not delete its own audit events.

## Artifact cleanup

The database commit is authoritative. After all selected database deletions have finished, artifact deletion runs without holding a database transaction across filesystem I/O. Immediately before each unlink, the command performs an indexed database recheck for any remaining `scan_runs.artifact_key` with the same value. A surviving pointer protects the file and is reported as `referenced`; retention never assumes artifact keys are unique under corruption or manual database changes.

Filesystem deletion refuses unsafe keys, symlinked parents, non-regular targets, and files whose device, inode, size, or modification time changed after inspection. It fsyncs the parent directory after unlink. Missing files are treated as already converged.

An unavailable final database reference check fails closed and leaves the artifact untouched. An artifact-storage outage, changed file, or I/O failure does not roll back a committed database deletion. The object is now an ordinary unreferenced artifact, and the applied report sets `reconcile_required`. Investigate the exact cleanup event and run the separate reconciler in dry-run mode:

```bash
docker compose exec -T api \
  python -m app.maintenance.reconcile_artifacts \
  --min-age-hours 24 --max-delete 1000 --json
```

Only apply reconciliation after reviewing its missing-reference and orphan report. A crash after database commit but before artifact unlink has the same recoverable orphan outcome.

Exit codes are:

- `0`: dry run or apply completed without deferred artifact failures;
- `1`: unexpected database or application failure;
- `2`: invalid input, missing project/configuration, or another retention command already owns the global lock;
- `3`: database retention completed, but changed/failed artifact cleanup requires operator follow-up;
- `130`: interrupted by `SIGINT`;
- `143`: interrupted by `SIGTERM` (`128 + 15`).

## Capacity and scheduling

Migration `0020_run_retention_indexes` builds restart-safe concurrent indexes for artifact-pointer checks and every cascading or set-null foreign-key path reached when a run is deleted, including comparison, finding, occurrence, resource, item, permission, and item-history descendants. Apply that migration before using retention on a populated deployment. Monitor its concurrent index builds like any production schema change; CI exercises both the migration and a real cascade against PostgreSQL 19.

The planning query ranks terminal runs across the selected scope. A project filter reduces its working set and is strongly recommended for the first pass and for very large installations. Run maintenance away from ingest peaks, monitor query duration, lock waits, WAL, replica lag, filesystem latency, and orphan counts, and keep normal database/artifact free-space alarms active.

There is no enabled cron job or default retention decision. Use an operator-controlled timer with the [lifecycle runner](operator-lifecycle.md), or another reviewed system that captures/reviews a dry run, enforces single execution, records the applied report and alerts on non-zero exit. Each destructive lifecycle approval authorizes one attempt; it does not approve fresh future deletion sets automatically. Audit, finding, backup and legal-retention policies remain separate decisions; this command prunes scan runs only.
