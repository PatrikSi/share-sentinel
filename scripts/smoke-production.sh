#!/usr/bin/env bash
set -euo pipefail

base_url="${1:?usage: smoke-production.sh BASE_URL HOSTNAME [ADMIN_EMAIL]}"
hostname="${2:?usage: smoke-production.sh BASE_URL HOSTNAME [ADMIN_EMAIL]}"
admin_email="${3:-admin@example.com}"
admin_password="${SHARE_SENTINEL_SMOKE_PASSWORD:?set SHARE_SENTINEL_SMOKE_PASSWORD}"
gateway_body_limit="${SHARE_SENTINEL_SMOKE_GATEWAY_MAX_BYTES:-}"
gateway_default_body_limit="${SHARE_SENTINEL_SMOKE_GATEWAY_DEFAULT_MAX_BYTES:-}"
gateway_ui_body_limit="${SHARE_SENTINEL_SMOKE_GATEWAY_UI_MAX_BYTES:-}"
gateway_upload_slots="${SHARE_SENTINEL_SMOKE_GATEWAY_UPLOAD_SLOTS:-}"
script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
curl_args=(--connect-timeout 3 --max-time 10)
temp_dir=$(mktemp -d)

cleanup() {
  rm -rf "$temp_dir"
}
trap cleanup EXIT

request_until_status() {
  local url="$1"
  local output="$2"
  local status=""
  for _ in $(seq 1 60); do
    status=$(curl "${curl_args[@]}" -sS -o "$output" -w "%{http_code}" -H "Host: $hostname" "$url" || true)
    if [[ "$status" == "200" ]]; then
      echo "$status"
      return 0
    fi
    sleep 1
  done
  echo "$status"
  return 1
}

health_headers="$temp_dir/health-headers.txt"
health_status=$(request_until_status "${base_url%/}/api/healthz" "$temp_dir/health.json")
jq -e '.ok == true' "$temp_dir/health.json" >/dev/null
curl "${curl_args[@]}" -fsS -o /dev/null -D "$health_headers" -H "Host: $hostname" "${base_url%/}/api/healthz"
grep -qi '^X-Content-Type-Options: nosniff' "$health_headers"

unconfigured_host="unconfigured.share-sentinel.invalid"
if [[ "$hostname" == "$unconfigured_host" ]]; then
  unconfigured_host="alternate.share-sentinel.invalid"
fi
host_isolation_status=$(curl "${curl_args[@]}" -sS -o "$temp_dir/unconfigured-host.txt" -w "%{http_code}" \
  -H "Host: $unconfigured_host" "${base_url%/}/api/healthz")
[[ "$host_isolation_status" == "404" ]]

ready_status=$(request_until_status "${base_url%/}/api/healthz/ready" "$temp_dir/ready.json")
jq -e '.ok == true and (.checks | to_entries | all(.value == "ok"))' "$temp_dir/ready.json" >/dev/null

body_limit_status="skipped"
artifact_route_intermediate_status="skipped"
artifact_inflight_status="skipped"
if [[ -n "$gateway_body_limit" ]]; then
  if [[ ! "$gateway_body_limit" =~ ^[0-9]+$ ]] || (( ${#gateway_body_limit} > 8 )); then
    echo "FAIL: SHARE_SENTINEL_SMOKE_GATEWAY_MAX_BYTES must be between 1 and 16777216" >&2
    exit 2
  fi
  gateway_body_limit_value=$((10#$gateway_body_limit))
  if (( gateway_body_limit_value < 1 || gateway_body_limit_value > 16777216 )); then
    echo "FAIL: SHARE_SENTINEL_SMOKE_GATEWAY_MAX_BYTES must be between 1 and 16777216" >&2
    exit 2
  fi
  oversized_body="$temp_dir/oversized-multipart.bin"
  head -c "$((gateway_body_limit_value + 1))" /dev/zero > "$oversized_body"
  body_limit_status=$(curl "${curl_args[@]}" -sS -o "$temp_dir/body-limit.txt" -w "%{http_code}" \
    -H "Host: $hostname" \
    -H "Content-Type: multipart/form-data; boundary=share-sentinel-smoke" \
    --data-binary "@$oversized_body" \
    "${base_url%/}/api/projects/00000000-0000-0000-0000-000000000001/runs/00000000-0000-0000-0000-000000000001/artifact")
  [[ "$body_limit_status" == "413" ]]
fi

default_body_limit_status="skipped"
if [[ -n "$gateway_default_body_limit" ]]; then
  if [[ ! "$gateway_default_body_limit" =~ ^[0-9]+$ ]] || (( ${#gateway_default_body_limit} > 8 )); then
    echo "FAIL: SHARE_SENTINEL_SMOKE_GATEWAY_DEFAULT_MAX_BYTES must be between 1 and 16777216" >&2
    exit 2
  fi
  gateway_default_body_limit_value=$((10#$gateway_default_body_limit))
  if (( gateway_default_body_limit_value < 1 || gateway_default_body_limit_value > 16777216 )); then
    echo "FAIL: SHARE_SENTINEL_SMOKE_GATEWAY_DEFAULT_MAX_BYTES must be between 1 and 16777216" >&2
    exit 2
  fi
  if [[ -n "$gateway_body_limit" ]] && (( gateway_default_body_limit_value >= gateway_body_limit_value )); then
    echo "FAIL: smoke limits must prove a distinct artifact allowance (default < artifact)" >&2
    exit 2
  fi
  oversized_json="$temp_dir/oversized-default-body.json"
  head -c "$((gateway_default_body_limit_value + 1))" /dev/zero > "$oversized_json"
  default_body_limit_status=$(curl "${curl_args[@]}" -sS -o "$temp_dir/default-body-limit.txt" -w "%{http_code}" \
    -H "Host: $hostname" \
    -H "Content-Type: application/json" \
    --data-binary "@$oversized_json" \
    "${base_url%/}/api/auth/login")
  [[ "$default_body_limit_status" == "413" ]]

  if [[ -n "$gateway_body_limit" ]]; then
    intermediate_artifact="$temp_dir/intermediate-artifact-body.bin"
    head -c "$((gateway_default_body_limit_value + 1))" /dev/zero > "$intermediate_artifact"
    artifact_route_intermediate_status=$(curl "${curl_args[@]}" -sS -o "$temp_dir/intermediate-artifact.txt" -w "%{http_code}" \
      -H "Host: $hostname" \
      -H "Content-Type: application/octet-stream" \
      --data-binary "@$intermediate_artifact" \
      "${base_url%/}/api/projects/00000000-0000-0000-0000-000000000001/runs/00000000-0000-0000-0000-000000000001/artifact")
    if [[ "$artifact_route_intermediate_status" == "413" ]]; then
      echo "FAIL: artifact upload route received the smaller default body limit" >&2
      exit 1
    fi
  fi
fi

ui_body_limit_status="skipped"
if [[ -n "$gateway_ui_body_limit" ]]; then
  if [[ ! "$gateway_ui_body_limit" =~ ^[0-9]+$ ]] || (( ${#gateway_ui_body_limit} > 8 )); then
    echo "FAIL: SHARE_SENTINEL_SMOKE_GATEWAY_UI_MAX_BYTES must be between 1 and 16777216" >&2
    exit 2
  fi
  gateway_ui_body_limit_value=$((10#$gateway_ui_body_limit))
  if (( gateway_ui_body_limit_value < 1 || gateway_ui_body_limit_value > 16777216 )); then
    echo "FAIL: SHARE_SENTINEL_SMOKE_GATEWAY_UI_MAX_BYTES must be between 1 and 16777216" >&2
    exit 2
  fi
  oversized_ui_body="$temp_dir/oversized-ui-body.bin"
  head -c "$((gateway_ui_body_limit_value + 1))" /dev/zero > "$oversized_ui_body"
  ui_body_limit_status=$(curl "${curl_args[@]}" -sS -o "$temp_dir/ui-body-limit.txt" -w "%{http_code}" \
    -H "Host: $hostname" -H "Content-Type: application/octet-stream" \
    --data-binary "@$oversized_ui_body" "${base_url%/}/projects")
  [[ "$ui_body_limit_status" == "413" ]]
fi

if [[ -n "$gateway_upload_slots" ]]; then
  if [[ ! "$gateway_upload_slots" =~ ^[0-9]+$ ]] || (( 10#$gateway_upload_slots < 1 || 10#$gateway_upload_slots > 8 )); then
    echo "FAIL: SHARE_SENTINEL_SMOKE_GATEWAY_UPLOAD_SLOTS must be between 1 and 8" >&2
    exit 2
  fi
  if [[ -z "$gateway_body_limit" || -z "$gateway_default_body_limit" ]]; then
    echo "FAIL: upload-slot smoke requires both gateway body-limit smoke settings" >&2
    exit 2
  fi
  if (( gateway_default_body_limit_value > 65536 )); then
    echo "FAIL: upload-slot smoke requires a default test limit at or below 65536 bytes" >&2
    exit 2
  fi
  slow_body_bytes=$((gateway_default_body_limit_value + 1))
  slow_rate=$(((slow_body_bytes + 7) / 8))
  artifact_url="${base_url%/}/api/projects/00000000-0000-0000-0000-000000000001/runs/00000000-0000-0000-0000-000000000001/artifact"
  upload_pids=()
  for ((slot = 0; slot < 10#$gateway_upload_slots; slot++)); do
    slot_status_file="$temp_dir/artifact-slot-$slot.status"
    (
      head -c "$slow_body_bytes" /dev/zero | curl "${curl_args[@]}" --max-time 20 --limit-rate "$slow_rate" \
        -sS -o /dev/null -w "%{http_code}" -H "Host: $hostname" \
        -H "Content-Type: application/octet-stream" --data-binary @- "$artifact_url" \
        > "$slot_status_file"
    ) &
    upload_pids+=("$!")
  done
  sleep 1
  artifact_inflight_status=$(head -c "$slow_body_bytes" /dev/zero | curl "${curl_args[@]}" -sS -o /dev/null \
    -w "%{http_code}" -H "Host: $hostname" -H "Content-Type: application/octet-stream" \
    --data-binary @- "$artifact_url")
  for upload_pid in "${upload_pids[@]}"; do
    wait "$upload_pid"
  done
  for ((slot = 0; slot < 10#$gateway_upload_slots; slot++)); do
    slot_status=$(<"$temp_dir/artifact-slot-$slot.status")
    if [[ "$slot_status" == "429" || ! "$slot_status" =~ ^[0-9]{3}$ ]]; then
      echo "FAIL: upload slot $slot was not admitted as expected (status=$slot_status)" >&2
      exit 1
    fi
  done
  [[ "$artifact_inflight_status" == "429" ]]
fi

docs_status=$(curl "${curl_args[@]}" -sS -o "$temp_dir/docs.json" -w "%{http_code}" -H "Host: $hostname" "${base_url%/}/api/docs")
[[ "$docs_status" == "404" ]]

ui_status=$(curl "${curl_args[@]}" -sS -o "$temp_dir/ui.html" -w "%{http_code}" -H "Host: $hostname" "${base_url%/}/projects")
[[ "$ui_status" == "200" ]]
grep -qi '<!doctype html>' "$temp_dir/ui.html"
"$script_dir/check-ui-shell.sh" "$base_url" "$hostname"

login_payload=$(jq -nc --arg email "$admin_email" --arg password "$admin_password" '{email: $email, password: $password}')
login_status=$(curl "${curl_args[@]}" -sS -o "$temp_dir/login.json" -D "$temp_dir/login-headers.txt" -w "%{http_code}" -H "Host: $hostname" -H "content-type: application/json" --data-binary @- "${base_url%/}/api/auth/login" <<<"$login_payload")
[[ "$login_status" == "200" ]]
secure_cookies=$(grep -ic '^Set-Cookie:.*; Secure' "$temp_dir/login-headers.txt")
[[ "$secure_cookies" == "3" ]]

cors_status=$(curl "${curl_args[@]}" -sS -o /dev/null -D "$temp_dir/cors-headers.txt" -w "%{http_code}" -X OPTIONS -H "Host: $hostname" -H "Origin: https://$hostname" -H "Access-Control-Request-Method: POST" -H "Access-Control-Request-Headers: content-type,x-csrf-token" "${base_url%/}/api/auth/login")
[[ "$cors_status" == "200" ]]
grep -qi "^access-control-allow-origin: https://$hostname" "$temp_dir/cors-headers.txt"

echo "Production smoke passed: health=$health_status ready=$ready_status host_isolation=$host_isolation_status artifact_intermediate=$artifact_route_intermediate_status artifact_inflight=$artifact_inflight_status artifact_body_limit=$body_limit_status default_body_limit=$default_body_limit_status ui_body_limit=$ui_body_limit_status docs=$docs_status ui=$ui_status secure_cookies=$secure_cookies cors=$cors_status"
