#!/usr/bin/env bash
set -euo pipefail

root_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
dynamic_config="$root_dir/deploy/traefik/routes.yml"
rendered=$(mktemp)

cleanup() {
  rm -f "$rendered"
}
trap cleanup EXIT

if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
  echo "FAIL: Docker Compose is required" >&2
  exit 1
fi
if ! command -v jq >/dev/null 2>&1; then
  echo "FAIL: jq is required" >&2
  exit 1
fi
if [[ ! -r "$dynamic_config" ]]; then
  echo "FAIL: Traefik dynamic configuration is missing: $dynamic_config" >&2
  exit 1
fi

(cd "$root_dir" && docker compose "$@" config --format json) > "$rendered"

app_host=$(jq -r '.services.gateway.environment.APP_HOST // ""' "$rendered")
hostname_pattern='^([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(\.([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?))*$'
if (( ${#app_host} > 253 )) || [[ ! "$app_host" =~ $hostname_pattern ]]; then
  echo "FAIL: gateway APP_HOST must be one canonical DNS name or IPv4-style host" >&2
  exit 1
fi

jq -e --arg postgres_context "$root_dir/deploy/postgres" --arg gateway_context "$root_dir/deploy/gateway" '
  def has_security($service):
    (.services[$service].security_opt // []) | index("no-new-privileges:true") != null;
  def drops_all($service):
    (.services[$service].cap_drop // []) | map(ascii_upcase) | index("ALL") != null;
  def read_only($service):
    .services[$service].read_only == true;
  def networks_are($service; $expected):
    ((.services[$service].networks // {}) | keys | sort) == ($expected | sort);
  def has_writable_mount($service; $target):
    any((.services[$service].volumes // [])[];
      .target == $target and (.read_only // false) == false
    );
  def local_build($service; $context):
    .services[$service].pull_policy == "build"
    and .services[$service].build.context == $context
    and (.services[$service].build.dockerfile // "Dockerfile") == "Dockerfile"
    and (.services[$service].build.dockerfile_inline // null) == null;

  (.services.gateway.command | join(" ")) as $gateway_command
  | (.services.gateway.environment.GATEWAY_MAX_REQUEST_BODY_BYTES | tonumber) as $gateway_limit
  | (.services.gateway.environment.GATEWAY_DEFAULT_MAX_REQUEST_BODY_BYTES | tonumber) as $default_limit
  | (.services.gateway.environment.GATEWAY_UI_MAX_REQUEST_BODY_BYTES | tonumber) as $ui_limit
  | (.services.gateway.environment.GATEWAY_MAX_CONCURRENT_ARTIFACT_UPLOADS | tonumber) as $upload_slots
  | (.services.gateway.environment.GATEWAY_MAX_CONCURRENT_DEFAULT_API_REQUESTS | tonumber) as $default_slots
  | (.services.gateway.environment.GATEWAY_MAX_CONCURRENT_UI_REQUESTS | tonumber) as $ui_slots
  | (.services.gateway.environment.GATEWAY_REQUEST_READ_TIMEOUT_SECONDS | tonumber) as $read_timeout
  | (.services.api.environment.UPLOAD_MAX_BYTES | tonumber) as $api_limit
  | ($gateway_command | contains("--providers.file.filename=/etc/traefik/dynamic/routes.yml"))
    and (($gateway_command | contains("--providers.docker")) | not)
    and ([.services[] | (.volumes // [])[]? | select(.source == "/var/run/docker.sock")] | length == 0)
    and ($ui_limit > 0 and $ui_limit <= $default_limit and $default_limit <= $gateway_limit and $gateway_limit <= $api_limit)
    and ($upload_slots >= 1 and $upload_slots <= 32)
    and ($default_slots >= 1 and $default_slots <= 4096)
    and ($ui_slots >= 1 and $ui_slots <= 4096)
    and ($read_timeout >= 60 and $read_timeout <= 86400)
    and ($gateway_command | contains("--entrypoints.web.transport.respondingtimeouts.readtimeout=" + ($read_timeout | tostring) + "s"))
    and ((.services.gateway.healthcheck.test | join(" ")) | contains("APP_HOST"))
    and has_security("gateway") and drops_all("gateway") and read_only("gateway")
    and local_build("gateway"; $gateway_context)
    and has_security("api") and drops_all("api") and read_only("api")
    and has_security("worker") and drops_all("worker") and read_only("worker")
    and has_security("bootstrap") and drops_all("bootstrap") and read_only("bootstrap")
    and has_security("ui") and drops_all("ui")
    and has_security("db") and read_only("db")
    and local_build("db"; $postgres_context)
    and (.services.db.environment.PGDATA == "/var/lib/postgresql/19/docker")
    and has_writable_mount("db"; "/var/lib/postgresql")
    and ([.services.db.volumes[] | select(.target == "/var/lib/postgresql/data")] | length == 0)
    and has_security("redis") and read_only("redis")
    and has_writable_mount("gateway"; "/tmp")
    and has_writable_mount("api"; "/tmp")
    and has_writable_mount("api"; "/artifacts")
    and networks_are("gateway"; ["edge"])
    and networks_are("ui"; ["edge"])
    and networks_are("api"; ["control", "data", "edge"])
    and networks_are("worker"; ["control", "data"])
    and networks_are("bootstrap"; ["data"])
    and networks_are("db"; ["data"])
    and networks_are("redis"; ["control"])
    and (
      (.services.collector // null) == null
      or (
        has_security("collector") and drops_all("collector") and read_only("collector")
        and networks_are("collector"; ["edge"])
      )
    )
' "$rendered" >/dev/null

grep -Fq 'maxRequestBodyBytes: {{ env "GATEWAY_MAX_REQUEST_BODY_BYTES" }}' "$dynamic_config"
grep -Fq 'maxRequestBodyBytes: {{ env "GATEWAY_DEFAULT_MAX_REQUEST_BODY_BYTES" }}' "$dynamic_config"
grep -Fq 'maxRequestBodyBytes: {{ env "GATEWAY_UI_MAX_REQUEST_BODY_BYTES" }}' "$dynamic_config"
grep -Fq 'amount: {{ env "GATEWAY_MAX_CONCURRENT_ARTIFACT_UPLOADS" }}' "$dynamic_config"
grep -Fq 'amount: {{ env "GATEWAY_MAX_CONCURRENT_DEFAULT_API_REQUESTS" }}' "$dynamic_config"
grep -Fq 'amount: {{ env "GATEWAY_MAX_CONCURRENT_UI_REQUESTS" }}' "$dynamic_config"
[[ $(grep -Fc 'rule: '\''Host(`{{ env "APP_HOST" }}`)' "$dynamic_config") -eq 3 ]]
if grep -Eq 'Host\(`(localhost|127\.0\.0\.1)`\)' "$dynamic_config"; then
  echo "FAIL: alternate static Host rules multiply Traefik in-flight pools" >&2
  exit 1
fi
grep -Fq 'PathRegexp(`^/api/projects/[^/]+/runs/[^/]+/artifact$`)' "$dynamic_config"
awk '
  /api-artifact-upload:/ { in_router = 1; next }
  in_router && /^    [A-Za-z0-9_-]+:/ { in_router = 0 }
  in_router && /- api-artifact-inflight-limit/ { inflight_line = NR }
  in_router && /- api-artifact-request-body-limit/ { buffer_line = NR }
  END { exit !(inflight_line > 0 && buffer_line > inflight_line) }
' "$dynamic_config"
awk '
  /^    ui:/ { in_router = 1; next }
  in_router && /^    [A-Za-z0-9_-]+:/ { in_router = 0 }
  in_router && /- ui-inflight-limit/ { inflight_line = NR }
  in_router && /- ui-request-body-limit/ { buffer_line = NR }
  END { exit !(inflight_line > 0 && buffer_line > inflight_line) }
' "$dynamic_config"
grep -Fq 'url: http://api:8000' "$dynamic_config"
grep -Fq 'url: http://ui:3000' "$dynamic_config"
grep -Fq '"--no-access-log"' "$root_dir/api/Dockerfile"

echo "Compose hardening checks passed"
