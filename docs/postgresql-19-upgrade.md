# PostgreSQL 16 to 19 upgrade

This procedure migrates the reference single-host Compose deployment into a **new PostgreSQL 19 volume**. It preserves the PostgreSQL 16 volume for recovery. Schedule downtime: application writers and external collectors must remain stopped until validation finishes.

A PostgreSQL image change is not a database-format upgrade. PostgreSQL 19 requires a logical dump/restore, `pg_upgrade`, or logical replication when upgrading from an older major version. This runbook uses dump/restore; it does not automate `pg_upgrade`. See the [PostgreSQL 19 migration notes](https://www.postgresql.org/docs/19/release-19.html#RELEASE-19-MIGRATION).

## Storage and prerequisites

The new Compose configuration mounts `pgdata` at `/var/lib/postgresql` and sets `PGDATA=/var/lib/postgresql/19/docker`. The Debian image retains PostgreSQL UID/GID `999`, so the existing socket tmpfs ownership remains valid. The old configuration mounted the volume at `/var/lib/postgresql/data`.

Keep the existing volume name in the default configuration. If it contains a PostgreSQL 16 cluster at its root, the official PostgreSQL 19 entrypoint detects `PG_VERSION` there and refuses startup instead of initializing a new cluster beside it. Do not delete the marker, move the files to a `19/docker` directory, or force initialization. Those actions do not convert the database format. The [official image documentation](https://hub.docker.com/_/postgres#pgdata) explains the version-specific layout.

Before proceeding:

- Rehearse on restored copies and reserve enough disk for the old database, dump, new database, indexes, WAL, and backups. The small synthetic rehearsal below is not a capacity measurement.
- Keep both the old checkout/image set and the new checkout/image set available. The old checkout must still select PostgreSQL 16. Use one exact verified application-image tag across all components in the new environment; build or obtain those images before downtime.
- Retain the current administrator/database credentials, JWT secret, token pepper, artifact paths, and deployment project name. Do not run `bootstrap.sh --force` to generate replacement secrets for an existing deployment.
- Identify all existing Compose override files and external writers, including scheduled collectors and maintenance jobs. The commands below assume the reference named volumes and base Compose topology. Include existing overrides in the helper functions when they change those resources.
- Arrange an external maintenance page, firewall rule, or operator-only ingress allowlist, and disable automation that could restart the old stack. Hold that access restriction through validation and the final explicit admission step. Pausing collectors does not stop browser users or other API clients from writing.
- Protect and encrypt backups. Database dumps and artifact archives contain inventory evidence, password hashes, token digests, and potentially sensitive paths. Do not restore an unrelated or untrusted dump.

## 1. Identify the existing deployment

Replace the example paths and project name before running these commands. Use absolute paths and a private backup directory outside the repository and Docker volumes.

```bash
set -euo pipefail
umask 077

OLD_CHECKOUT=/absolute/path/to/old-checkout
NEW_CHECKOUT=/absolute/path/to/new-checkout
CURRENT_ENV=/absolute/protected/path/current.env
BACKUP_DIR=/absolute/protected/path/upgrade-backup
DEPLOYMENT_PROJECT=replace-with-existing-compose-project-name
PG19_DATA_VOLUME="${DEPLOYMENT_PROJECT}_pgdata19"
docker build --pull --no-cache -t share-sentinel-postgres:19.0-local1 "$NEW_CHECKOUT/deploy/postgres"
docker build --pull --no-cache -t share-sentinel-gateway:3.8.3-local1 "$NEW_CHECKOUT/deploy/gateway"
PG19_IMAGE=$(docker image inspect --format '{{.Id}}' share-sentinel-postgres:19.0-local1)

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
printf '%s\n' "$PG19_IMAGE" > "$BACKUP_DIR/postgres19-image-id.txt"

old_compose() {
  docker compose --project-name "$DEPLOYMENT_PROJECT" --env-file "$CURRENT_ENV" \
    -f "$OLD_CHECKOUT/docker-compose.yml" "$@"
}

old_compose config --quiet
OLD_DB_CONTAINER=$(old_compose ps -q db)
OLD_API_CONTAINER=$(old_compose ps -q api)
OLD_REDIS_CONTAINER=$(old_compose ps -q redis)
test -n "$OLD_DB_CONTAINER"
test -n "$OLD_API_CONTAINER"
test -n "$OLD_REDIS_CONTAINER"

OLD_DB_VOLUME=$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}}' "$OLD_DB_CONTAINER")
ARTIFACTS_VOLUME=$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/artifacts"}}{{.Name}}{{end}}{{end}}' "$OLD_API_CONTAINER")
REDIS_VOLUME=$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}' "$OLD_REDIS_CONTAINER")
test -n "$OLD_DB_VOLUME"
test -n "$ARTIFACTS_VOLUME"
test -n "$REDIS_VOLUME"

old_compose exec -T db psql -X -v ON_ERROR_STOP=1 -U share_sentinel \
  -d share_sentinel -Atc 'SHOW server_version; SHOW data_directory;'
git -C "$OLD_CHECKOUT" rev-parse HEAD > "$BACKUP_DIR/old-source-commit.txt"
cp "$CURRENT_ENV" "$BACKUP_DIR/original.env"
```

Stop if the server is not PostgreSQL 16, any expected named-volume lookup is empty, or the project/volume identities differ from the intended deployment. Adapt the procedure for bind mounts or a non-reference topology rather than guessing volume names. Review and retain the local PostgreSQL 19 image used for both the migration client and target. Keep the recorded ID with the backup and avoid rebuilding or retagging it during migration.

## 2. Quiesce writers and take one recovery point

Apply the maintenance access restriction and pause external collectors, application integrations, and maintenance schedules. Stop ingress and application writers, including the old bootstrap job, while leaving PostgreSQL available for the dump:

```bash
old_compose stop gateway api worker bootstrap
```

Confirm no other process writes to this database or artifact volume. Capture table counts and the current Alembic revision:

```bash
old_compose exec -T db psql -X -v ON_ERROR_STOP=1 -U share_sentinel \
  -d share_sentinel -At > "$BACKUP_DIR/table-counts16.txt" <<'SQL'
SELECT format('SELECT %L, count(*) FROM %I.%I;', tablename, schemaname, tablename)
FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename
\gexec
SQL

old_compose exec -T db psql -X -v ON_ERROR_STOP=1 -U share_sentinel \
  -d share_sentinel -Atc 'SELECT version_num FROM alembic_version;' \
  > "$BACKUP_DIR/alembic16.txt"
```

Use the PostgreSQL 19 dump client against the old server. Sharing the old database container's network namespace avoids exposing a database port. Supply the existing database password through the environment, not a command-line value:

```bash
read -rsp 'Existing PostgreSQL password: ' PGPASSWORD
printf '\n'
export PGPASSWORD
docker run --rm --network "container:$OLD_DB_CONTAINER" --env PGPASSWORD \
  --entrypoint pg_dump "$PG19_IMAGE" \
  --host 127.0.0.1 --username share_sentinel --dbname share_sentinel \
  --format=custom --no-owner --no-acl > "$BACKUP_DIR/share-sentinel16.dump"
unset PGPASSWORD
test -s "$BACKUP_DIR/share-sentinel16.dump"
```

The reference deployment uses one PostgreSQL role, created again by the target image. This dump does not migrate cluster-wide custom roles or tablespaces. Deployments with additional roles, extensions, or tablespaces need an additional reviewed migration plan.

Stop PostgreSQL and Redis before making cold volume archives. Keep these archives and the original volumes until the new deployment and recovery plan have been accepted:

```bash
old_compose stop db redis
for entry in "$OLD_DB_VOLUME:pgdata16.tar" \
             "$ARTIFACTS_VOLUME:artifacts.tar" \
             "$REDIS_VOLUME:redisdata-before-upgrade.tar"; do
  volume=${entry%%:*}
  archive=${entry#*:}
  docker run --rm --network none \
    --mount "type=volume,source=$volume,target=/source,readonly" \
    --entrypoint tar "$PG19_IMAGE" --numeric-owner -cf - -C /source . \
    > "$BACKUP_DIR/$archive"
done
sha256sum "$BACKUP_DIR/share-sentinel16.dump" "$BACKUP_DIR/"*.tar \
  > "$BACKUP_DIR/checksums.sha256"
```

Back up `collector_output` and any separately hosted SharePoint SQLite state if they are part of the deployment. Keep database and artifact backups together: a database-only restore can leave retained runs pointing to missing files.

## 3. Start only a fresh PostgreSQL 19 database

Copy the protected environment for the new checkout and change only the intended release/settings values. Preserve secrets and the Compose project identity. Do not start bootstrap or application services yet.

```bash
NEW_ENV="$BACKUP_DIR/new-deployment.env"
cp "$CURRENT_ENV" "$NEW_ENV"
chmod 600 "$NEW_ENV"
# Edit NEW_ENV to select the exact new application-image tag and required settings.
export PG19_DATA_VOLUME

if docker volume inspect "$PG19_DATA_VOLUME" >/dev/null 2>&1; then
  echo 'Choose a new, unused PostgreSQL 19 volume name before continuing.' >&2
  exit 1
fi
docker volume create "$PG19_DATA_VOLUME"

cat > "$BACKUP_DIR/pg19-data.yml" <<'YAML'
volumes:
  pgdata:
    external: true
    name: ${PG19_DATA_VOLUME:?set PG19_DATA_VOLUME}
YAML

new_compose() {
  docker compose --project-name "$DEPLOYMENT_PROJECT" --env-file "$NEW_ENV" \
    -f "$NEW_CHECKOUT/docker-compose.yml" -f "$BACKUP_DIR/pg19-data.yml" "$@"
}

new_compose config --quiet
test "$(docker image inspect --format '{{.Id}}' share-sentinel-postgres:19.0-local1)" = "$PG19_IMAGE"
new_compose up --no-build --pull never -d --no-deps --wait --wait-timeout 180 db
test "$(docker inspect --format '{{.Image}}' "$(new_compose ps -q db)")" = "$PG19_IMAGE"
test "$(new_compose exec -T db psql -X -U share_sentinel -d share_sentinel \
  -Atc 'SHOW data_directory;')" = /var/lib/postgresql/19/docker
test "$(new_compose exec -T db psql -X -U share_sentinel -d share_sentinel \
  -Atc "SELECT count(*) FROM pg_tables WHERE schemaname='public';")" = 0
```

Inspect the rendered database image and mount before starting it. The override must select the newly created volume, not `OLD_DB_VOLUME`. Keep `pg19-data.yml` and `PG19_DATA_VOLUME` as protected deployment configuration and include them in every subsequent command; omitting the override returns to the original volume and its intentional old-data startup guard.

## 4. Restore and validate before bootstrap

```bash
sha256sum --check "$BACKUP_DIR/checksums.sha256"

new_compose exec -T db pg_restore --username share_sentinel \
  --dbname share_sentinel --exit-on-error --single-transaction \
  --no-owner --no-privileges < "$BACKUP_DIR/share-sentinel16.dump"

new_compose exec -T db psql -X -v ON_ERROR_STOP=1 -U share_sentinel \
  -d share_sentinel -At > "$BACKUP_DIR/table-counts19.txt" <<'SQL'
SELECT format('SELECT %L, count(*) FROM %I.%I;', tablename, schemaname, tablename)
FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename
\gexec
SQL
diff -u "$BACKUP_DIR/table-counts16.txt" "$BACKUP_DIR/table-counts19.txt"

new_compose exec -T db psql -X -v ON_ERROR_STOP=1 -U share_sentinel \
  -d share_sentinel -c 'SELECT version_num FROM alembic_version;' \
  -c "SELECT extname, extversion FROM pg_extension WHERE extname='pg_trgm';" \
  -c 'ANALYZE;'
```

Restore failure, count mismatch, missing extensions, or an unexpected revision is a stop condition. Inspect the error and retain the failed target for diagnosis; create another empty target for a fresh attempt. Do not rerun a partial restore over populated application tables.

A logical restore rebuilds indexes using the target server. PostgreSQL 19 changes locale-provider behavior in full-text search and `pg_trgm`; a separate `pg_upgrade` procedure may require reindexing those indexes and recomputing stored text-search values. Check database/collation versions and the release notes for the actual source locale/provider. Do not treat `ALTER ... REFRESH COLLATION VERSION` as a replacement for rebuilding affected indexes. Source databases using non-default string escaping should use the version-19 dump client shown above.

Only after restore validation succeeds, run bootstrap and bring up the services without the gateway. Keep the external maintenance restriction active:

```bash
new_compose up --no-build --no-deps --exit-code-from bootstrap bootstrap
new_compose up --no-build -d --wait --wait-timeout 180 db redis api worker ui
```

If the selected release also upgrades Redis, apply its documented persistence/backup checks before admitting writers. Redis 8 can upgrade supported Redis 7.x datasets, but a rollback must restore the pre-upgrade Redis files; pointing Redis 7.4 at files already written by Redis 8 is not a recovery plan.

Before resuming external writers, verify service readiness, a retained project/run and its raw artifact digest, inventory and permission evidence, source/finding history, audit attribution, saved investigations, and an isolated synthetic upload/ingest. Check a newly generated identifier to detect a missed sequence restore. Workers may resume previously accepted work during these checks; that can advance derived state and audit history after the backup point.

If the gateway is the only ingress, leave it stopped until operator-only access can be enforced. Start it for route/browser/ingest smoke checks only while the external maintenance restriction or operator allowlist remains effective:

```bash
new_compose up --no-build -d --wait --wait-timeout 180 gateway
```

Run the deployment's route and ingest smoke commands with the correct configured Host, TLS, and synthetic account. Count checks alone do not prove application behavior or backup integrity. **Admit production writers only after all checks are accepted:** remove the maintenance restriction, then resume external integrations, collectors, and maintenance schedules. Record that cutover time; do not treat starting the gateway as approval to admit users.

## Recovery and rollback

Before production writers are admitted, stop the new gateway, API, worker, bootstrap, Redis, and database if validation fails. Keep the external maintenance restriction active and retain the failed PostgreSQL 19 volume and logs. Select the old checkout, original protected environment, old application-image set, and original PostgreSQL 16 volume. Retain the PostgreSQL 19 override for later diagnosis; do not apply it to the old checkout.

For rollback **before production writers have been admitted**, the following creates recovery copies of the pre-upgrade Redis and artifact volumes, leaving their upgraded counterparts intact. Supply the original database volume explicitly:

```bash
new_compose stop gateway api worker bootstrap redis db
sha256sum --check "$BACKUP_DIR/checksums.sha256"
REDIS_RECOVERY_VOLUME="${DEPLOYMENT_PROJECT}_redis74_recovery"
ARTIFACTS_RECOVERY_VOLUME="${DEPLOYMENT_PROJECT}_artifacts_recovery"
export OLD_DB_VOLUME REDIS_RECOVERY_VOLUME ARTIFACTS_RECOVERY_VOLUME

restore_new_volume() {
  local destination="$1" archive="$2"
  if docker volume inspect "$destination" >/dev/null 2>&1; then
    echo 'Choose an unused recovery volume name; do not overwrite existing data.' >&2
    return 1
  fi
  docker volume create "$destination"
  docker run --rm --network none \
    --mount "type=volume,source=$destination,target=/restore" \
    --mount "type=bind,source=$BACKUP_DIR,target=/backup,readonly" \
    --entrypoint tar "$PG19_IMAGE" --numeric-owner -xpf "/backup/$archive" -C /restore
}
restore_new_volume "$REDIS_RECOVERY_VOLUME" redisdata-before-upgrade.tar
restore_new_volume "$ARTIFACTS_RECOVERY_VOLUME" artifacts.tar

cat > "$BACKUP_DIR/rollback-data.yml" <<'YAML'
volumes:
  pgdata:
    external: true
    name: ${OLD_DB_VOLUME:?set OLD_DB_VOLUME}
  redisdata:
    external: true
    name: ${REDIS_RECOVERY_VOLUME:?set REDIS_RECOVERY_VOLUME}
  artifacts:
    external: true
    name: ${ARTIFACTS_RECOVERY_VOLUME:?set ARTIFACTS_RECOVERY_VOLUME}
YAML

docker compose --project-name "$DEPLOYMENT_PROJECT" --env-file "$CURRENT_ENV" \
  -f "$OLD_CHECKOUT/docker-compose.yml" -f "$BACKUP_DIR/rollback-data.yml" \
  config --quiet
docker compose --project-name "$DEPLOYMENT_PROJECT" --env-file "$CURRENT_ENV" \
  -f "$OLD_CHECKOUT/docker-compose.yml" -f "$BACKUP_DIR/rollback-data.yml" \
  up -d --wait --wait-timeout 180
```

Include any original deployment-specific override files before `rollback-data.yml`. Check the original database's version and readiness, validate the old application, and retain the recovery-volume overrides for subsequent starts before reopening ingress. Restore the separately backed-up collector state if it advanced during cutover. Do not empty upgraded volumes to make an older image start.

Once real writes have reached PostgreSQL 19, the PostgreSQL 16 volume is stale. Returning to it loses those changes unless an additional reconciliation/recovery plan preserves them. This procedure does not provide automatic reverse migration or zero-data-loss rollback after cutover.

Never use `docker compose down -v`, `docker volume prune`, or remove either database volume as part of this migration. Keep backups, manifests, environment files, checksums, and both data volumes through the deployment's acceptance and retention period.

## Verification scope

On 2026-12-03, a disposable rehearsal used PostgreSQL 16.16 and 19.0, the application Alembic chain through `0021_saved_view_definition_trust`, and synthetic auth/project/source/run/inventory/permission/comparison/finding/audit/saved-investigation rows. Counts and serialized row-content hashes matched across all 23 public tables after a PostgreSQL 19 custom dump and transactional restore. Unicode, JSONB, enums, large item sizes, the next audit sequence value, `pg_trgm`, `pg_input_is_valid`, and SHA-256 queries were checked. All 10 real-PostgreSQL evidence-history tests passed on PostgreSQL 19.

The official PostgreSQL 19 entrypoint was also started against a stopped synthetic PostgreSQL 16 root-layout volume: it exited `1` with old-database guidance and the source `PG_VERSION` remained `16`. The rehearsal used new temporary data directories and a disposable Docker network; it did not use an existing deployment, `.env`, or production volume. It does not establish production-sized migration time, restore headroom, custom-extension compatibility, or the recoverability of a particular deployment's artifact backups.
