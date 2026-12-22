# Operator maintenance and recovery

Maintenance is a local Linux operator command, `python -m app.maintenance.lifecycle`, with durable PostgreSQL plans and run history. It has no HTTP execution or restore endpoint. It does not choose retention periods, recovery objectives or a timer for a deployment. Destructive work and cold backups require explicit policy opt-in and approval of one concrete plan. No maintenance schedule is enabled by default.

Use the application's Python 3.15 API dependencies and apply migration `0024_maintenance_jobs` before using this command. Export the intended deployment's `DATABASE_URL` (and `PGPASSWORD` when the URL omits a password) into a private operator environment. Do not copy production secrets into a command argument or shell history. The operator needs database administration and artifact filesystem access. Backup/rehearsal additionally needs local Docker administration; keep that privilege outside API/worker containers. This is equivalent to host administration, not an ordinary project role.

## Policy and approval

Store the complete JSON policy in an absolute, operator-owned regular file with mode `0600`; symlinks, unknown fields, oversized inputs and implicit project scopes are rejected. This disabled example is a starting point, not a recommended legal retention period:

```json
{
  "version": 1,
  "schedules": [{
    "id": "11111111-1111-4111-8111-111111111111",
    "label": "Reviewed project retention",
    "operation": "retention_apply",
    "enabled": false,
    "allow_destructive": false,
    "storage_path": "/srv/share-sentinel/artifacts",
    "interval_seconds": 86400,
    "timeout_seconds": 900,
    "notify_projects": ["22222222-2222-4222-8222-222222222222"],
    "retention": {
      "project_id": "22222222-2222-4222-8222-222222222222",
      "min_age_days": 90,
      "max_delete": 100,
      "preserve_newest_per_project": 5,
      "preserve_newest_per_source": 2
    }
  }]
}
```

For global retention explicitly use `"all_projects": true` and omit `project_id`. Configure is dry-run-first:

```bash
python -m app.maintenance.lifecycle configure --policy-file /secure/operator-policy.json
python -m app.maintenance.lifecycle configure --policy-file /secure/operator-policy.json \
  --confirm-policy-sha256 REVIEWED_POLICY_SHA256
python -m app.maintenance.lifecycle plan \
  --schedule-id 11111111-1111-4111-8111-111111111111
```

Review the returned details, candidate set and `plan_sha256`. Plans expire after 24 hours by default (`plan --valid-hours` accepts 1–168). Approve the exact returned ID and hash:

```bash
python -m app.maintenance.lifecycle approve --plan-id RETURNED_PLAN_UUID \
  --plan-sha256 REVIEWED_PLAN_SHA256 --operator OPERATOR_LABEL
```

Then edit the private policy to set `enabled: true`, `allow_destructive: true` and `plan_id` to that approved ID; repeat configure dry run and exact confirmation. Import is a complete declared policy: omitted schedules are disabled. Editing the policy file alone does not change the stored policy.

```bash
python -m app.maintenance.lifecycle tick
python -m app.maintenance.lifecycle history --limit 20
```

An operator-controlled timer may invoke `tick`; one invocation runs at most three due jobs. Intervals are at least 900 seconds, with a per-operation deadline of 30–7200 seconds. A database session advisory lock serializes lifecycle commands and a claimed job has an owner token, 30-second renewable lease and schedule revision fence. A second tick does not execute the same running job. `tick --schedule-id UUID` is an explicit manual run regardless of its next due time.

`retention_plan` and `reconcile_plan` may run on a timer without deletion. An approved `retention_apply` or `reconcile_apply` authorizes **one attempt**, including an interrupted or partly committed attempt. The approval is consumed and the schedule disabled at claim; re-enabling it cannot replay that approval. Create and review a new plan for each batch. Retention uses the existing [run-retention safeguards](run-retention.md), live-plan comparison and per-run locks. Reconciliation binds the stored exact file identities and rechecks database references immediately before unlink; changed candidates are skipped, never replaced with other files. Scan, reference, deletion, report and byte limits fail explicitly rather than hiding a partial plan.

## Failure, history and notifications

History records `running`, `succeeded`, `failed`, `interrupted` or `abandoned`, operation, policy hash, timestamps and bounded result details. A nonzero tick exit requires inspection. Notifications carry run/schedule IDs, operation and safe error codes, not artifact paths or destination credentials. Set `notify_projects` only to existing projects with configured [notification destinations](notifications.md); events use the shared durable outbox. A missing/deleted notification project does not roll back already completed maintenance.

A missed lease becomes `abandoned` on the next tick, with no automatic destructive retry. Backup/destructive schedules are disabled after abandonment. Interruption and timeouts cannot undo a committed deletion, a completed Docker stop, or an already written backup file. Inspect history and existing retention audit events; reconcile artifacts in dry-run mode after partial cleanup. A policy import/revision change stops a child at its next heartbeat; it cannot reverse prior commits. History pruning removes at most 100 terminal run records per executed schedule, older than that schedule's 7–365-day history policy. Approval plans and backup directories are retained; they are not automatically deleted.

Enabled backup schedules emit a stable `backup_stale` event after their configured age threshold, including when no backup has ever succeeded. Monitoring depends on an external timer actually invoking `tick`; a stopped operator timer cannot send its own outage alert. Monitor timer exit status externally. Staleness uses successful backup completion, not a successful restore or a production recovery guarantee.

## Cold backup prerequisites

Cold backup pauses the deployment. Set up an external maintenance response/access restriction for **every** ingress path before approval/execution. Keep external collectors and other writers paused throughout backup and validation, and hold the restriction until the final explicit admit-writers step. The runner probes `/`, `/api/health` and `/api/projects` on the configured URL/Host and requires HTTP `503`; this proves those probes only. The operator must account for alternate proxies, directly published API ports, local scripts and other database clients. A probe cannot establish their absence. Do not run deployment/bootstrap commands or restart the Docker daemon during this workflow.

The current gateway uses a static Traefik file provider; the lifecycle tool does not silently rewrite/reload its routes. Establish your site's maintenance response outside this tool, then verify it from all actual ingress locations. A stopped gateway or `401`/`404` response does not satisfy the `503` contract.

Backup supports one existing Compose project, named Postgres/Redis/artifact volumes and one container per known service. Postgres 19 and Redis 8.12 must match approved exact image identities. For the locally built `share-sentinel-postgres:19.0-local1` service, set `postgres_image_id` in the trusted backup options to its full local `sha256:` image ID after building and reviewing it. The runner requires that exact image and its `io.share-sentinel.postgres-base` label equal the approved official PostgreSQL19 base; a mutable local tag alone is never accepted. This label is build provenance, not independent publisher authentication. Bootstrap must already have finished and the Compose-profile collector must be stopped. Unknown services, replicas, bind-backed data volumes, image drift, changed source configuration and a mismatched control-database identity fail before stopping any writer. This deliberately does not cover custom topology or another PostgreSQL major; use an explicitly reviewed deployment-specific procedure for those cases.

Create an existing mode-`0700` private backup root. Use absolute paths without symlinks for it and the source Compose/environment files. The environment file must be mode `0600`; Compose must not be group/world writable. Add a disabled `backup` schedule with these options (retain the scheduling fields above as needed):

```json
{
  "compose_project": "YOUR_EXISTING_COMPOSE_PROJECT",
  "compose_file": "/srv/share-sentinel/docker-compose.yml",
  "env_file": "/srv/share-sentinel/.env",
  "backup_root": "/secure/share-sentinel-backups",
  "maintenance_base_url": "https://maintenance-entrypoint.example.invalid",
  "expected_host": "share-sentinel.example.invalid",
  "external_writers_paused": true,
  "ingress_maintenance_confirmed": true,
  "max_files": 100000,
  "max_bytes": 10737418240,
  "stale_after_hours": 48,
  "validate_resumed_ingestion": false
}
```

Before approving a local-image backup, obtain the full image ID with `docker image inspect share-sentinel-postgres:19.0-local1 --format '{{.Id}}'` and add it as `postgres_image_id` to the options above. The exact ID/base label are bound into the plan and completed manifest. Restore validation requires the same explicit policy ID, verifies the retained local image/base label before target creation, and starts by exact ID with `--pull never`. Retain that image alongside recovery evidence. A rebuilt or relabelled image requires a new policy and approval; no image is pulled implicitly for this PostgreSQL restore.

Omitting `postgres_image_id` preserves existing policy/approval hashes and version1 manifests only for the historical official `postgres:19.0@sha256:f8f9045d6c44914ba11f543c384de341695e210d2af440c6b82a409de20a80c6` pin. It does not admit the new local service or another official digest. To validate a legacy backup, retain that old exact image locally and use the legacy options without the new field; its restore is also resolved to an exact local ID with pulls disabled. Redis retains its existing exact pin.

Use the plan/approve/configure sequence above; enable with `allow_disruptive_backup: true` and `plan_id`. The plan binds the Compose project, exact container IDs/images/prior running states, fixed writer list (`api`, `worker`, `bootstrap`, `notifications`), named volumes, database identity and configuration hashes. Current external pause/maintenance assertions and the `503` probes remain mandatory at execution. The source plan becomes invalid if deployment identities or captured running states change.

Disposable PostgreSQL, Redis and copy containers have explicit memory/swap, CPU and 256-process limits. Defaults are 2048MiB for PostgreSQL, 512MiB for Redis/copy and two CPUs each. The approved backup options may set `restore_postgres_memory_mib` (512–32768), `restore_redis_memory_mib` (128–8192), `copy_memory_mib` (128–2048) and `validation_cpus` (1–8). Changing these limits changes the approval scope. PostgreSQL/Redis root filesystems are read-only with small temporary filesystems; restored data lives only in the new labelled volumes. An OOM or resource limit is a failed rehearsal, never evidence that the deployment fits those limits.

The runner durably writes `source-state.json` before any stop, stops the exact planned writer IDs, saves Redis, stops Redis and copies its cold persistence files and artifacts. Postgres remains running; a repeatable-read exported snapshot binds the custom-format database dump and table counts. Manifests include file hashes/sizes, database counts/sequences/artifact references, Redis key count, configuration hashes and UTC boundaries. The selected Compose file and environment file are copied privately, so the backup contains credentials and notification encryption keys stored there. Back up referenced external certificates/keys, Compose override files and external secret stores separately; the tool does not discover or copy them. Keep copies encrypted in your approved backup store with separate access/retention controls.

Data copies are uncompressed regular files and directories: links, special files, traversal keys, duplicate paths and count/byte/manifest limits are rejected. There is no tar/zip extraction. Backup hash validation detects changes relative to the retained expected manifest hash; it is not a signature or protection against an administrator who can replace both the backup and its approval evidence.

## Validate and resume

After **either success or failure**, the source stays in maintenance and stopped writers are not automatically restarted. Find the backup directory by its run UUID and retain the result's `manifest_sha256` separately. Incomplete directories have recovery state but no complete manifest and cannot be restored as successful backups.

Configure a `restore_validate` schedule pointing to the same backup options, `backup_id` equal to the completed backup run UUID, and `backup_manifest_sha256` equal to that independently retained hash. It creates a new internal Docker network, new unnamed volumes and new labelled Postgres/Redis containers. It accepts no existing restore target. It verifies hashes, restores without owner/ACL replay, compares all captured public-table counts and sequences, checks validated foreign keys and artifact references, and compares the durable `ingest_jobs` stream boundaries, group/consumer names, pending message IDs/owners/delivery counts and last-delivered IDs. Elapsed idle/inactive metrics are excluded; volatile keys may expire and global key counts are informational. Queue metadata is capped at 50 groups, 1000 total consumers/pending entries and 256KiB; exceeding a cap fails explicitly. This semantic check does not scan every historical stream entry; complete Redis persistence files remain hash-verified. SQL dumps are trusted executable database input; only restore a backup from a trusted source. Configuration secrets are verified but are not loaded into these disposable application environments.

Set `backup.validate_resumed_ingestion: true` to additionally start the exact captured worker image, restricted to the disposable internal network, read-only artifacts and bounded resources. That exact worker image must remain available locally; retain your deployment image digests/archives separately for disaster recovery. When the snapshot contains pending ingestion, this waits up to 120 seconds (or half the job deadline) for those at-most-1000 captured run IDs to become `COMPLETE`. Failed, delayed or stale-ingesting jobs that cannot complete in that window fail validation; the tool does not alter their retry clocks or pretend a queue replay succeeded. A snapshot with no pending work reports `application_resume_tested: false`. Comparison/finding jobs, live collectors, SMTP/webhook delivery and external identity providers are not platform recovery checks here.

The measured restore elapsed time and backup age are observations for this rehearsal. They are not production RTO/RPO commitments or a measurement of data lost after the snapshot. Record your own last acknowledged write/collector watermark, external secret availability and end-to-end admission checks when establishing recovery objectives. Rehearsals clean up only their labelled resources; `SIGKILL`, machine loss or a Docker failure can leave them behind. Use durable resource records to clean only those targets:

```bash
python -m app.maintenance.lifecycle cleanup-validation \
  --schedule-id BACKUP_OR_RESTORE_SCHEDULE_UUID --backup-id BACKUP_RUN_UUID
```

Keep the source restricted while explicitly resuming its saved running containers:

```bash
python -m app.maintenance.lifecycle resume-backup-source \
  --run-id BACKUP_RUN_UUID --plan-sha256 REVIEWED_BACKUP_PLAN_SHA256
```

Resume checks the entire saved ID/image/project/service set first and starts only previously running Redis/API/worker/notification containers by exact ID. It never uses `compose up`, starts bootstrap, starts a previously stopped optional service, or opens ingress. After an interrupted stop request, wait for the recorded stop deadline and verify container state; a timed-out Docker client does not cancel a stop already accepted by the daemon. A surviving copy helper must be removed through `cleanup-validation` before resume. Repeated resume is safe for already-running saved containers. If a container has been replaced, do not bypass the identity check: review the retained state and perform a deployment-specific recovery.

Verify source database/API/worker health, pending work, artifact access and your restricted user workflow. Verify the separately backed-up secrets and recovery evidence. Only then explicitly remove the external maintenance restriction and resume collectors/admit writers. The source environment is never replaced with the disposable restore. A real disaster restore/promotion is a separate operator-approved deployment procedure; [Postgres major upgrade guidance](postgresql-19-upgrade.md) also preserves source volumes and rollback boundaries.
