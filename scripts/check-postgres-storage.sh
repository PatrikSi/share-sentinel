#!/usr/bin/env bash
set -euo pipefail

image="${1:?usage: check-postgres-storage.sh POSTGRES_IMAGE}"
test_volume="share-sentinel-pg-storage-$(od -An -N 8 -tx1 /dev/urandom | tr -d ' \n')"
test_container="${test_volume}-check"
output=$(mktemp)

cleanup() {
  docker rm -f "$test_container" >/dev/null 2>&1 || true
  docker volume rm "$test_volume" >/dev/null 2>&1 || true
  rm -f "$output"
}
trap cleanup EXIT

docker volume create --label share-sentinel.test=postgres-storage "$test_volume" >/dev/null
docker run --rm --network none --mount "type=volume,source=$test_volume,target=/evidence" \
  --entrypoint sh "$image" -c 'printf "16\n" > /evidence/PG_VERSION; printf "preserve-me\n" > /evidence/retained-marker'

result=0
timeout 30s docker run --rm --name "$test_container" --network none \
  -e PGDATA=/var/lib/postgresql/19/docker -e POSTGRES_PASSWORD=SyntheticStorageCheck123 \
  --mount "type=volume,source=$test_volume,target=/var/lib/postgresql" \
  "$image" >"$output" 2>&1 || result=$?
if [[ "$result" != "1" ]] || ! grep -Fq 'there appears to be PostgreSQL data' "$output"; then
  printf 'FAIL: expected an explicit legacy-storage rejection; exit=%s\n' "$result" >&2
  cat "$output" >&2
  exit 1
fi

docker run --rm --network none --mount "type=volume,source=$test_volume,target=/evidence,readonly" \
  --entrypoint sh "$image" -c \
  'test "$(cat /evidence/PG_VERSION)" = 16 && test "$(cat /evidence/retained-marker)" = preserve-me && test ! -e /evidence/19/docker/PG_VERSION'

echo "PostgreSQL legacy storage was rejected without replacing the retained markers"
