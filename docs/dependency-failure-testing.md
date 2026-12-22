# Dependency failure and recovery validation

These are opt-in, synthetic tests for an approved disposable environment. They do not operate an existing deployment or establish production recovery objectives. The [operator lifecycle](operator-lifecycle.md) handles reviewed retention, cold backups and fresh-target restore separately. The implementation ledger tracks remaining campaign gates rather than counting a component test as complete recovery.

## Pinned service persistence

`scripts/check-service-persistence.py` requires Python on a POSIX host, Docker administration and an approved test daemon. It reads the public Compose and Dockerfile pins, pulls official `linux/amd64` sources and target Redis, builds the target PostgreSQL service, records its base and build ID, and creates labelled disposable containers and volumes. It does not read `.env`, change Docker context, expose ports, mount deployment directories or select an existing data volume.

For the implemented same-major update, run from the repository with a **new output file** in a private directory:

```bash
python scripts/check-service-persistence.py \
  --source-postgres-image postgres:19.0@sha256:f8f9045d6c44914ba11f543c384de341695e210d2af440c6b82a409de20a80c6 \
  --source-redis-image redis:8.12.2@sha256:f0f308ce3b9a22a57e11df9e8d7fdfc48daf4351c3ca3d2c017a2fb0e9df071a \
  --output /private/service-persistence.json
```

The target pins come from `docker-compose.yml` and the referenced Dockerfiles. Existing names are rejected and post-create ownership/identity is verified before any mount. All services have no network, read-only root filesystems and CPU/memory/PID bounds. PostgreSQL uses its versioned `/var/lib/postgresql/19` parent directory. Redis uses AOF with synchronous append. Docker stdout/stderr go to private files with kernel-enforced 64 KiB limits before bounded parent reads; exceeding a limit fails the check. Cleanup checks exact ownership, continues other owned resources after a failure, and reports incomplete cleanup as failure. It never uses global prune.

The December 22 run verified 100 PostgreSQL rows across the switch to the local 19.0 build, sequence 101 after another insert, 101 rows after restart, and matching stored/actual default database collation version 2.41. It then deliberately changed **only that disposable fixture's** `PG_VERSION` marker to 18 and verified refusal. This is not a real 18→19 migration test or all-collation clearance; follow the [major-upgrade runbook](postgresql-19-upgrade.md) for a deployment-specific upgrade.

Redis 8.12.2 restart checks and the previous 8.12.0→8.12.2 rehearsal preserved three stream entries, consumer-group state, a pending message's owner/delivery count and a durable key through update and another restart. A one-second volatile key expired normally. Elapsed pending idle times are excluded from equality. This small fixture is not a full application queue or session recovery test.

Successful output includes exact image identities and verified cleanup. A timed-out/killed Docker client does not cancel work already accepted by the daemon. A killed host/process can leave labelled test resources, and produces no successful report. Inspect the exact `ss-persistence-*` resource identities/labels and daemon state before manual cleanup; do not remove another concurrent rehearsal's resources.

## SMTP receiver and error boundaries

`api/tests/test_notification_smtp_network.py` starts a loopback-only SMTP receiver with a generated synthetic CA. Only the synthetic hostname's DNS resolution is replaced; TCP, SMTP, certificate/hostname verification, STARTTLS/implicit TLS and submission are real. No recipient is forwarded mail. The cases cover authenticated submission after verified TLS, refusal to authenticate without required TLS, invalid certificates, auth/sender/recipient rejection, temporary recipient/DATA failures, slow greeting/handshake deadlines and lost acknowledgements. Retry/lost-ack submissions retain identical Message-ID and body.

Permanent certificate/capability failures now use `SMTP_TLS_INVALID` / `SMTP_CAPABILITY_UNAVAILABLE`; permanent auth/sender/recipient rejection has a distinct safe code. Temporary SMTP rejection remains retryable. Raw server responses, recipient dictionaries and credentials are not durable error messages. Lost acknowledgement remains `SMTP_OUTCOME_UNCONFIRMED`: an SMTP receiver may already have accepted the message. SMTP success confirms submission, not inbox arrival. These classifications follow the established [Python 3.15 SMTP client contract](https://docs.python.org/3.15/library/smtplib.html).

From the locked API environment, run the focused receiver/queue contracts against a disposable PostgreSQL database:

```bash
python -m pytest -q -p no:cacheprovider \
  tests/test_notifications.py tests/test_notifications_postgres.py \
  tests/test_notification_network.py tests/test_notification_smtp_network.py \
  tests/test_service_persistence_tool.py
```

Set `NOTIFICATIONS_TEST_DATABASE_URL` only in that isolated environment. The recorded complete focused run passes 82 tests without skips; an independent reviewer replayed the 61 cases that do not require PostgreSQL, including all actual SMTP/TLS and HTTPS cases. Published/deployed images, real recipients, external DNS/egress, live identity providers and production recovery remain separate checks.

## Two API processes and Redis failure

`api/tests/test_dependency_resilience_postgres.py` starts two actual Uvicorn processes with real HTTP, PostgreSQL and Redis clients. It uses a reserved non-listening loopback socket for deterministic Redis refusal, rather than stopping a shared server. Ordinary project reads remain available; login/export/upload admission fails closed with 503, without an artifact pointer/file or leaked local admission slot.

The existing login-helper fallback counters are process-local. Recording two failures in process A blocks A but leaves B's helper counter empty; actual HTTP login returns 429 in A and remains fail-closed with 503 in B. This is not a globally available outage login service. With real Redis available, both APIs share export capacity. Killing only the process holding a lease leaves capacity reserved until its actual 30-second Redis-time expiry; the surviving API then acquires/releases it and continues project reads.

## Interrupted retention and unlink recovery

`api/tests/test_dependency_work_recovery_postgres.py` calls the actual retention/reconciliation functions on a fixture-owned project. A narrow barrier identifies the first committed deletion/audit, then the parent kills only that retention child. The committed row stays deleted, its artifact remains, no false batch-completion audit appears, and the dead connection releases its database lock. A newly generated plan removes the remaining two eligible runs; reconciliation removes the one orphan left by the crash. The newest run and every other project's run/artifact remain intact. This tests the operation functions; it does not bypass or replace the production CLI's reviewed fingerprint/approval flow.

A separate case removes write permission from the three owned artifact directories while running as a non-root POSIX user. Actual OS unlink failures leave recoverable files and produce three failed cleanup audits plus `reconcile_required`; restoring directory permissions lets ordinary reconciliation converge. This is an actual filesystem error, not a mocked unlink.

`test_dependency_fixture_cleanup_postgres.py` also injects fixture setup, seed, API-close and child-start failures. Every owned schema/engine/process/Pipe endpoint must be cleaned even when an earlier teardown raises. These regressions preserve two independently found test-harness cleanup corrections.

Set `DEPENDENCY_RESILIENCE_TEST_DATABASE_URL` and `DEPENDENCY_RESILIENCE_TEST_REDIS_URL` only to the approved disposable PostgreSQL and loopback Redis services. From the locked cross-component environment, as a non-root POSIX user:

```sh
python -m pytest -q -p no:cacheprovider \
  tests/test_dependency_resilience_postgres.py \
  tests/test_dependency_work_recovery_postgres.py \
  tests/test_dependency_fixture_cleanup_postgres.py
```

All eight repository cases pass on native Python 3.15.3/PostgreSQL 19/Redis 8.12.2, including the real lease-expiry wait. A separate reviewer replayed the four recovery cases and original four cleanup proofs, then reviewed the final portable regression copy. [Exact files and evidence](engineering/evidence/2026-12-20-process-recovery.json).

## Interrupted comparison and durable worker boundaries

`worker/tests/test_comparison_recovery_postgres.py` runs the actual comparison coordinator in an owned child, pauses immediately after a real committed resource or item checkpoint, then sends SIGKILL only to that child. A fresh process resumes the same comparison. Both phases preserve four resource-change rows, six item-change rows, the original frozen policy configuration and attempt count, exactly one completion audit and unchanged results after duplicate dispatch. The PostgreSQL session advisory lock is verified released before resumption. This is direct synthetic worker dispatch, not a production queue-outage campaign.

The companion `test_comparison_batches_postgres.py` covers actual resource/item SQL equivalence, checkpoint/claim state and UUID-owned Redis pending-message reclamation. From the worker directory in the locked API+worker development union, set `WORKER_CONTRACT_TEST_DATABASE_URL` and `WORKER_CONTRACT_TEST_REDIS_URL` only to the disposable owned services (the API dependency-resilience test URLs are accepted fallbacks):

```sh
python -m pytest -q -p no:cacheprovider \
  tests/test_comparison_batches_postgres.py \
  tests/test_comparison_recovery_postgres.py
```

These six opt-in native cases are also selected explicitly by the strict [native gate](reference/testing.md). Independent root replay of the exact worker source passes all457 worker tests, no skips, including the six native cases. [Reviewed extraction/recovery evidence](engineering/evidence/2026-12-20-worker-boundaries.json) and [ADR0015](adr/0015-worker-processing-boundaries.md) record transaction ownership, unchanged algorithms and exact runtime scope.

Final merged-worker backup resume is recorded below. ASGI upload lost-ack/worker-redelivery security tests and operator restore rehearsals retain their own narrower evidence; they are not relabelled as TCP/proxy or production fault campaigns. Actual application-browser workflows remain a separate gate.

## Merged backend backup, recovery and feature acceptance

The December21 rehearsal uses the committed d25b4c6 API/worker byte sets after the identity read API, inventory/worker extraction, authorization and heartbeat fixes. Both immutable images match the clean archived source, including API migrations. All resources are newly label-owned and removed after validation; no deployment volumes, recipients or environment were used. [Exact images, harness/source checks, failed setup attempts and results](engineering/evidence/2026-12-21-merged-backend-recovery.json).

A small schema2 artifact carries inventory, two identity nodes, one nonzero membership edge and matching direct permission evidence. A harness-only postcommit barrier stops the actual source worker after physical line9, and the parent verifies committed rows/identity digest plus immutable policy revision1 before SIGKILL. Actual identity reads still return409 while the run is INGESTING. Publish policy revision2, retain the original Redis pending ID/owner/delivery count and use real XCLAIM idle ageing; queued bytes are unchanged.

The existing configured/plan-approved operator performs the real cold backup. A fresh-target restore verifies database rows/sequences, artifact references/hashes and Redis stream/group/PEL state before starting the ordinary final-image worker. A bounded read-only pre-cleanup observer checks the target through actual audited API reads, then always invokes original cleanup. It does not replace worker, claim or restore decisions. The ordinary worker completes the same run with exact original identity keys/digest, one policy revision1 finding/occurrence and zero pending entries, while the current policy remains revision2.

Two real PostgreSQL-backed login sessions and an actual API Redis rate-limit key test expiry after the completed backup: the current session returns200, expired stored session401, and the expired TTL key is not resurrected. These are PostgreSQL refresh/session records, not Redis sessions. The synthetic source has no external writers by construction; a maintenance503 probe does not establish that fact in a deployment.

Observed backup duration is3.226s for38tables/199,247bytes/one artifact reference; fresh restore validation is10.354s for38tables/50rows/11sequences. These are synthetic observations, not production RPO/RTO, zero-loss, throughput or exactly-once recipient guarantees. Five setup attempts are retained as failures, including readiness, pinned Redis entrypoint capability, wrong health route and operator Docker host-bind context; none was relabelled as a product defect or restore pass. The final93.109s rehearsal and ownership-filtered zero-resource cleanup pass.

The same owned stack verifies actual TLS/HMAC webhook retry/delivery, terminal failure and explicit redrive, cancellation, stale destination revisions, policy publication/conflict/preview/history/rollback and completed membership/token denials. UI workflows and live vendor/native Windows behavior remain separate gates; a backend HTTP response is not a browser pass.

## Final Compose, ingest and HTTP posture smoke

The December21 final local image set also passes the unchanged CI operational scripts on two new sequential Compose projects. Development startup/bootstrap, full doctor (zero failures/warnings), routes, ordinary JSON ingest and synthetic SharePoint artifact ingest/comparison pass. A fresh production-style project passes Host isolation, disabled docs, separate artifact/default/UI body limits, two-slot upload admission, secure-cookie attributes and CORS. Collector help and SharePoint help run with no network. [Exact inputs, commands, results and limits](engineering/evidence/2026-12-21-final-compose-smoke.json).

All ten operational commands pass in the134.674s campaign. Ordinary ingest completes with three endpoints/three resources/six items and one expected collection issue. SharePoint proves two moves/two exact item renames/one removal while resource aggregate coverage remains explicitly inexact. Production HTTP checks include404 wrong Host/docs,413 body limits,429 upload admission and three Secure cookie attributes; these are HTTP-loopback posture checks, not TLS termination or intended-deployment acceptance.

The new private default-inert coordinator is independently reviewed; the CI/Compose/smoke commands are unchanged. Two earlier fixture failures remain preserved: an internal-only edge did not publish a host port, and a private archive's0700 public route directory prevented the capabilities-dropped gateway reading configuration. The final fixture restores shipping edge semantics and normalizes only the public tracked Traefik subtree, with a same-image/no-network/caps-dropped read preflight. Existing deployments, secrets and source/image behavior are unchanged.

Fourteen service containers, ten volumes and six networks are removed across both projects; three transient preflight/help invocations exit cleanly. Exact owner/project/ID checks plus independent final owner/prefix queries find zero remaining resources. This verifies local Compose wiring and API/worker artifact workflows; application JavaScript/browser, live vendor/native Windows, remote publication and retained service advisories remain separate evidence.

## Final actual-backend browser acceptance

The final immutable Nginx/API/worker set passes64 workflow checks across Chromium22, Firefox21 and WebKit21, with zero observed JavaScript errors or omitted diagnostics. Normal UI login, source delivery/redrive, secret handoff, revision conflicts, bounded policy preview/rollback, immutable occurrences, explicit identity paths/direct records/unknown coverage and completed role demotion/403 withdrawal/reinstatement are exercised against fresh synthetic services. [Complete source, workflow and attempt evidence](engineering/evidence/2026-12-21-real-backend-browser.json).

The successful run takes129.051s including the repeated backend recovery rehearsal; all owned source/restore resources are removed. Earlier readiness and CSS-observation mistakes remain failed harness evidence. A subsequent diagnostic proves WebKit's second page reached the tool container's256 process/thread limit before authentication, with no OOM. A separately reviewed one-line helper change gives only the browser512 tasks, retaining UI256, twoCPU/twoGiB, deadlines, mounts and assertions. All21 native preparation cases and exact argument comparisons pass before the final run. Resource snapshots are taken before keeper contexts and are not full-run peaks or deployment sizing.

The notification event is explicitly seeded; it is not a clock-transition proof. History remains below50 revisions, so this browser slice does not claim a next-page exercise. Mobile checks cover Chromium390px policy geometry and actual app-dark mode. The browser tool uses its declared default user/capabilities and writable profile; no sandbox, accessibility-conformance, native Safari, live provider, production TLS or remote-CI certification is inferred.
