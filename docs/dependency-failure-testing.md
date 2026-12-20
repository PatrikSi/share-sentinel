# Dependency failure and recovery validation

These are opt-in, synthetic tests for an approved disposable environment. They do not operate an existing deployment or establish production recovery objectives. The [operator lifecycle](operator-lifecycle.md) handles reviewed retention, cold backups and fresh-target restore separately. The implementation ledger tracks remaining campaign gates rather than counting a component test as complete recovery.

## Pinned service persistence

`scripts/check-service-persistence.py` requires Python on a POSIX host, Docker administration and an approved test daemon. It reads only the tracked public Compose image pins, pulls exact official `linux/amd64` source/target images and creates its own labelled containers/volumes. It does not read `.env`, change Docker context, expose ports, mount deployment directories or select an existing data volume.

For the implemented same-major update, run from the repository with a **new output file** in a private directory:

```bash
python scripts/check-service-persistence.py \
  --source-postgres-image postgres:19.0@sha256:4ea94de574c17f0372722806c949757050fbb1cd7648410fe45d6bba275cc00e \
  --source-redis-image redis:8.12.0@sha256:56a1737794e36c3ebe8a4544a8ab421af3ab1a6488fb2238aec228c404933fed \
  --output /private/service-persistence.json
```

The target pins come from `docker-compose.yml`. Existing names are rejected and post-create ownership/identity is verified before any mount. All services have no network, read-only root filesystems and CPU/memory/PID bounds. PostgreSQL uses its versioned `/var/lib/postgresql/19` parent directory. Redis uses AOF with synchronous append. Docker stdout/stderr go to private files with kernel-enforced 64 KiB limits before bounded parent reads; exceeding a limit fails the check. Cleanup checks exact ownership, continues other owned resources after a failure, and reports incomplete cleanup as failure. It never uses global prune.

The actual native Python 3.15 rehearsal verified 100 PostgreSQL rows across the refreshed 19.0 digest, sequence 101 after another insert, 101 rows after restart, and matching stored/actual default database collation version 2.41. It then deliberately changed **only that disposable fixture's** `PG_VERSION` marker to 18 and verified refusal. This is not a real 18→19 migration test or all-collation clearance; follow the [major-upgrade runbook](postgresql-19-upgrade.md) for a deployment-specific upgrade.

Redis 8.12.0→8.12.2 preserved three stream entries, consumer-group state, a pending message's owner/delivery count and a durable key through update and another restart. A one-second volatile key expired normally. Elapsed pending idle times are excluded from equality. This small fixture is not a full application queue or session recovery test.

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

Two-API Redis-outage/admission/crash recovery, interrupted comparison/retention, artifact unlink failure, final merged-worker backup resume and full cross-feature image validation remain open in the programme ledger. Existing ASGI upload lost-ack/worker-redelivery security tests and operator restore rehearsals have their own narrower evidence; they are not silently relabelled as TCP/proxy or production fault campaigns.
