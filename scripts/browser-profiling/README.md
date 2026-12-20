# Synthetic browser profiling

This opt-in developer tool compares **local immutable Share Sentinel UI images** against the same small synthetic API. It creates its own internal Docker network and containers, publishes no host ports, and accepts no URL, credential, existing project or production target. A local Unix Docker socket on Linux/amd64 is required; TCP/SSH contexts are refused. Socket forwarding remains the operator's responsibility. The launcher does not pull images, install packages, change Docker settings or access an existing deployment.

The fixture contains one project/run/item and empty findings/comparison changes, with a fixed 80ms API delay. It checks login, dashboard, inventory, run Diagnostics, findings and comparison. It is not a backend, large-DOM, capacity, concurrency, WAN, mobile-device or SLO benchmark. It uses trusted local development images; the browser container is not a sandbox for arbitrary third-party websites.

## Prepare a reproducible local run

Use Docker, Python 3.12+ and Node 26/npm for setup. The browser package and image are both pinned to Playwright 1.65.1 so their browser revisions match. This version deliberately reproduces the measured cohort; a future upgrade needs a new controlled comparison. The package is a separate development tool, not a UI runtime dependency.

```bash
npm ci --prefix scripts/browser-profiling --ignore-scripts --omit=optional

docker pull node:26.15.1-alpine@sha256:5f34ae846dc28d3666d2929d94301a3cf79ca946c36f467525ee869dfb171e33
docker pull mcr.microsoft.com/playwright:v1.65.1-noble@sha256:1507cbfc550a63a6b7396791ca4f00df17beb56342d2447b3f106c306f525579

PROFILING_WORK=$(mktemp -d /tmp/share-sentinel-browser-XXXXXX)
mkdir "$PROFILING_WORK/source"
git archive HEAD ui | tar -x -C "$PROFILING_WORK/source"
docker build -t share-sentinel-ui-profile:current "$PROFILING_WORK/source/ui"
PROFILING_IMAGE_ID=$(docker image inspect --format '{{.Id}}' share-sentinel-ui-profile:current)
PROFILING_SOURCE_SHA=$(git rev-parse HEAD)
python3 - "$PROFILING_WORK/variants.json" "$PROFILING_IMAGE_ID" "$PROFILING_SOURCE_SHA" <<'PY'
import json, sys
from pathlib import Path
Path(sys.argv[1]).write_text(json.dumps([
    {"label": "current", "image_id": sys.argv[2], "source_revision": sys.argv[3]}
]))
PY

# Preview creates no files, networks or containers.
python3 scripts/browser-profiling/run.py \
  --variants "$PROFILING_WORK/variants.json" --output-parent "$PROFILING_WORK/profiles"
# Validate the six route/action contracts in all three engines, cold only.
python3 scripts/browser-profiling/run.py \
  --variants "$PROFILING_WORK/variants.json" --output-parent "$PROFILING_WORK/profiles" --run --smoke
# Measure three cold/warm repetitions per image/engine/route.
python3 scripts/browser-profiling/run.py \
  --variants "$PROFILING_WORK/variants.json" --output-parent "$PROFILING_WORK/profiles" --run
```

A variants file contains one to three objects with exactly `label`, `image_id` (`sha256:` plus 64 hex digits) and the full declared 40 hex `source_revision`. Tags, registry names, arbitrary metadata and URLs are refused. Labels are short lowercase names. The image must already exist locally. The source revision is an operator declaration, not a provenance attestation. Build each comparison image from its recorded checkout/archive and retain its build evidence separately.

Defaults are three engines, three repetitions, 1440×1000/DPR1, light theme, en-US/UTC, and a 15 minute admission deadline. `--engines chromium` and `--repetitions 1` reduce a diagnostic run. Repetitions are limited to 1–5 and deadline to 15–900 seconds. The browser has a 2 CPU/2 GiB ceiling; each UI has 1 CPU/128 MiB and the fixture 1 CPU/256 MiB. The browser/fixture root filesystems are read-only with disposable tmpfs; UI startup may write its own runtime configuration. No application environment or credentials are forwarded, and container logging is disabled. Browser package installation requires network access separately; the measured containers use an internal network.

## Interpret the results

Each private `profile-<UUID>` directory contains only `samples.ndjson` and `manifest.json`. The manifest records source/lock hashes, immutable image IDs, declared UI revisions, data seed, browser/Node versions, conditions, status, omitted/failed counts and grouped summaries. A complete run exits0; route errors, omissions, interruption or unverifiable cleanup fail. Inspect status and sample counts before comparing results. Partial/interrupted profiles are not successful performance cohorts.

- Cold means a new browser context, with no HTTP-cache or storage reuse. Browser processes, filesystem/server caches and the shared host are not reset.
- Warm means a canonical **new document** in the same context after the cold action, with public HTTP assets eligible for cache reuse. It is not SPA navigation; the authenticated synthetic API stays `private, no-store` and is requested again.
- Visible/settled route readiness observes semantic content plus a 100 ms request-quiet window and two animation frames. It includes automation overhead. Pre-input document LCP is recorded separately and does not reset for SPA navigation.
- One trusted key types into email/four server filters, or activates Run Diagnostics. Input-to-settled includes debounce, asynchronous requests, quiet-window and observation overhead. EventTiming is observed with a 16 ms threshold; null/censored entries are not zero latency. These samples do not estimate INP.
- Long Tasks counts/durations appear only where the engine advertises support; otherwise they remain null. No attribution or DOM target is retained. The legacy W3C Long Tasks draft is discontinued; support is measured rather than assumed.
- ResourceTiming transfer/body bytes are browser-reported estimates, not packet captures or latency. Request events can include public cache hits, and cross-engine byte accounting can differ. API request counts include document authentication/workspace bootstrap.
- Summaries retain sample sizes, conventional median, minimum/maximum and nearest-rank empirical p95. At n≤5, p95 equals the maximum. Missing EventTiming entries retain their own observed/censored counts. Small samples on a shared host do not support statistical confidence, capacity or SLO claims. Rotated image order does not remove all interference.

Samples allow only route/image/engine enums, bounded numeric metrics and support booleans. URLs, query values, cookies, credentials, response bodies, paths, event targets, raw HAR, screenshots and browser traces are not written. Limits are 5,000 rows, 8 KiB per row and 20 MiB including a reserved 256 KiB manifest. Observer overflow is explicit and fails the cohort. New profiles use 0700directories/0600files and expire after seven days. The launcher removes expired managed pairs at the start; explicit pruning requires the same opt-in:

```bash
python3 scripts/browser-profiling/run.py --output-parent "$PROFILING_WORK/profiles" --run --prune-only
```

Pruning scans bounded entries, refuses symlinks, and leaves directories with unexpected files untouched, using the shared [profile format](../profile_format.py). Interruption retains an interrupted profile; a forced kill may leave exact counts unknown. Cleanup removes only containers/networks with the launcher's fresh ownership label. If cleanup cannot be verified, the command fails and prints that generated label; inspect it with `docker ps -a --filter label=share-sentinel.browser-profile=<printed-label>` and `docker network ls --filter label=share-sentinel.browser-profile=<printed-label>` before removing only those disposable resources. The launcher never removes images or existing volumes.

Review sanitized summaries before copying them into repository evidence. Raw private profiles remain subject to seven-day retention. Preserve unsuccessful runs and their limitations until reviewed rather than replacing them with successful rows.

## Focused checks and dependency notices

```bash
npm test --prefix scripts/browser-profiling
python3 -m unittest discover -s scripts/browser-profiling -p 'test_*.py'
npm audit --prefix scripts/browser-profiling
```

The Node/Python units test schema privacy, numeric/null semantics, faithful small-sample statistics, byte/row/observer bounds, private files, symlink refusal, local-target admission, explicit opt-in, cleanup ownership, interruption and retention. They do not prove actual browser/platform behavior; run the explicit synthetic smoke above for that.

Playwright and playwright-core 1.65.1 are Apache-2.0 development dependencies. npm preserves their `LICENSE` and `NOTICE` files (Microsoft/Puppeteer attribution); do not strip them from a redistributed tooling installation. Browser/system dependency notices remain in the upstream image, which is not repackaged here. See the [pinned upstream license](https://github.com/microsoft/playwright/blob/v1.65.1/LICENSE), [Playwright Docker guidance](https://playwright.dev/docs/docker), [EventTiming draft](https://www.w3.org/TR/2026/WD-event-timing-20261213/), [LCP draft](https://www.w3.org/TR/2026/WD-largest-contentful-paint-20261218/) and [discontinued Long Tasks draft](https://www.w3.org/TR/2026/DISC-longtasks-1-20261020/). This records engineering obligations, not legal clearance.
