#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 || ! "$1" =~ ^[0-9a-f]{64}$ ]]; then
  echo "Usage: check-ui-static-delivery.sh <running-ui-container-id>" >&2
  exit 2
fi

ui_container_id=$1
if [[ "$(docker inspect --type container --format '{{.State.Running}}' "$ui_container_id")" != true ]]; then
  echo "The selected UI container must already be running." >&2
  exit 2
fi

script_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
# Sharing this one container's network namespace avoids host ports, deployment
# DNS and gateway Host overrides. Only public UI files are requested.
docker run --rm --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  --user 1000:1000 --network "container:${ui_container_id}" \
  --tmpfs /tmp:size=16m,mode=1777 \
  --mount "type=bind,source=${script_root}/ui/scripts/check-static-delivery.mjs,target=/check-static-delivery.mjs,readonly" \
  --env "STATIC_ASSET_GZIP=${STATIC_ASSET_GZIP:-on}" \
  --entrypoint node \
  node:26.15.1-alpine@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33 \
  /check-static-delivery.mjs http://127.0.0.1:3000
