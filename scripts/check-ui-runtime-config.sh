#!/usr/bin/env bash
set -euo pipefail

image="${1:?usage: check-ui-runtime-config.sh UI_IMAGE}"

reject_setting() {
  local setting="$1"
  local output result
  if output=$(docker run --rm --network none -e "$setting" --entrypoint sh "$image" \
      -c /docker-entrypoint.d/40-runtime-config.sh 2>&1); then
    echo "FAIL: UI runtime settings accepted an invalid value" >&2
    exit 1
  else
    result=$?
  fi
  if [[ "$result" != "1" || "$output" != *"ERROR: VITE_"* ]]; then
    printf 'FAIL: runtime validation could not be checked (exit %s): %s\n' "$result" "$output" >&2
    exit 1
  fi
}

reject_setting 'VITE_API_BASE_URL=//untrusted.example'
reject_setting 'VITE_API_BASE_URL=///untrusted.example'
reject_setting 'VITE_API_BASE_URL=/'
reject_setting 'VITE_API_BASE_URL=/.'
reject_setting 'VITE_API_BASE_URL=/api/..'
reject_setting 'VITE_API_BASE_URL=/api/./v1'
reject_setting 'VITE_API_BASE_URL=/api/../v1'
reject_setting $'VITE_API_BASE_URL=/\\\n/untrusted.example'
reject_setting $'VITE_API_BASE_URL=/valid\n/also-valid'
reject_setting $'VITE_API_BASE_URL=/api\r'
reject_setting $'VITE_CSRF_COOKIE_NAME=valid\ninvalid"'
reject_setting $'VITE_CSRF_HEADER_NAME=valid\ninvalid"'

docker run --rm --network none -e VITE_API_BASE_URL=/runtime-api/ \
  -e VITE_CSRF_COOKIE_NAME=runtime_csrf -e VITE_CSRF_HEADER_NAME=x-runtime-csrf \
  --entrypoint sh "$image" -c \
  '/docker-entrypoint.d/40-runtime-config.sh && grep -Fq '\''apiBase:"/runtime-api"'\'' /usr/share/nginx/html/runtime-config.js'

docker run --rm --network none -e VITE_API_BASE_URL=/runtime-api/v1.0/ \
  --entrypoint sh "$image" -c /docker-entrypoint.d/40-runtime-config.sh

echo "UI runtime configuration checks passed"
