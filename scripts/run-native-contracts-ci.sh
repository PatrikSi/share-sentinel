#!/usr/bin/env bash
# CI-only disposable PostgreSQL from the same local Dockerfile shipped by Compose.
set -euo pipefail

if [[ $# != 2 || "$1" != "--output" ]]; then
  echo "Usage: $0 --output SUMMARY.json" >&2
  exit 2
fi
root_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
image=share-sentinel-postgres:native-contracts-ci
owner=$(cat /proc/sys/kernel/random/uuid)
container_name="ss-native-postgres-${owner}"
container_id=""
docker build --tag "$image" "$root_dir/deploy/postgres"

# Creation can succeed on the daemon even if the CLI never receives its ID.
# Resolve the unique intent by name, verify ownership, then remove by full ID.
cleanup() {
  local status=$? identity candidate
  trap - EXIT
  if ! identity=$(docker container inspect --format '{{.Id}} {{index .Config.Labels "share-sentinel.owner"}}' "$container_name"); then
    echo "FAIL: could not verify cleanup of $container_name" >&2
    exit 1
  fi
  candidate=${identity%% *}
  if [[ ! "$candidate" =~ ^[0-9a-f]{64}$ || "$identity" != "$candidate $owner" ||
        ( -n "$container_id" && "$candidate" != "$container_id" ) ]]; then
    echo "FAIL: refusing to remove an unverified PostgreSQL container" >&2
    exit 1
  fi
  if ! docker rm -f -v "$candidate" >/dev/null; then
    echo "FAIL: disposable native PostgreSQL cleanup failed" >&2
    status=1
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

created=$(docker create --pull never --name "$container_name" \
  --label share-sentinel.task=native-contracts-ci --label "share-sentinel.owner=$owner" \
  --publish 127.0.0.1::5432 \
  --memory 2g --cpus 2 --pids-limit 256 \
  --read-only --security-opt no-new-privileges:true \
  --tmpfs /tmp:size=64m,mode=1777 \
  --tmpfs /var/run/postgresql:size=16m,mode=3775,uid=999,gid=999 \
  --env POSTGRES_DB=share_sentinel_test \
  --env POSTGRES_USER=share_sentinel \
  --env POSTGRES_PASSWORD=NativeContractDatabasePassword123 \
  "$image")
[[ "$created" =~ ^[0-9a-f]{64}$ ]] || exit 1
container_id=$created
docker start "$container_id" >/dev/null
binding=$(docker port "$container_id" 5432/tcp)
if [[ ! "$binding" =~ ^127\.0\.0\.1:([0-9]+)$ ]]; then
  echo "FAIL: native PostgreSQL must publish one loopback-only TCP port" >&2
  exit 1
fi
port=${BASH_REMATCH[1]}
ready=false
deadline=$((SECONDS + 120))
while (( SECONDS < deadline )); do
  # The entrypoint's temporary Unix-socket-only server is not ready for tests.
  if timeout 3 docker exec "$container_id" pg_isready \
    --host 127.0.0.1 --port 5432 --timeout 1 \
    --username share_sentinel --dbname share_sentinel_test >/dev/null 2>&1; then
    ready=true
    break
  fi
  if [[ $(docker inspect --format '{{.State.Running}}' "$container_id") != true ]]; then
    break
  fi
  sleep 1
done
if [[ "$ready" != true ]]; then
  echo "FAIL: disposable native PostgreSQL did not reach TCP readiness within 120 seconds" >&2
  exit 1
fi

# Redis remains the existing loopback CI service; never read a deployment .env.
NATIVE_CONTRACT_DATABASE_URL="postgresql+psycopg://share_sentinel:NativeContractDatabasePassword123@127.0.0.1:${port}/share_sentinel_test" \
  python "$root_dir/scripts/run-native-contracts.py" "$@"
