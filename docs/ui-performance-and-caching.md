# UI delivery, loading and cache boundaries

Authenticated pages load as route modules. The requested page's public code prepares alongside session checking; authenticated navigation intent may prefetch code. Prefetch never reads project APIs, skips SaveData/slow connections and preserves visible loading/error/navigation states. Dashboard list filters/paging make one list request instead of reloading three unchanged insight endpoints. Active project work still polls even when filters omit its run.

Polling waits for the entire request graph to settle, pauses hidden/offline views, stops terminal work/logout/session errors, cancels changed scopes and uses bounded backoff/jitter. A known change to `is_sysadmin`, `is_active` or `is_approved` advances the client authentication generation, discarding old requests and workspace presentation immediately. This generation is separate from the server session version and does not detect unknown remote changes by itself. Every request still passes current server authorization.

Only descriptive finding-policy labels use memory reuse: 32 entries/8 MiB total, 256 KiB/entry and a 15-second presentation lifetime, scoped by API/subject/generation/project/query/snapshot/schema. A mounted view always requests fresh server admission; retained labels show a last-confirmed indicator and disappear on denial. Concurrent identical reference reads may coalesce. Identity/project changes, mutations and current-generation 401/403 responses invalidate reuse. Evidence, role/IAM, token/session, report/export/download and mutation response bodies never enter this store. Authenticated API JSON and JSON errors have explicit `private, no-store` policy; there is no server response/authorization cache or new 304 path.

## Inventory browsing

The files view requests extension counts when guided filters open. A URL that opens those filters loads the counts immediately. Closing or changing scope cancels stale reads. The standard inventory visit makes six page requests instead of seven. Listing loads derive the empty state as the request changes and revalidate on refresh, including when returning to an earlier page.

The table prepares connection, provider and assessment data once per row. Compact mode places evidence and actions alongside each other and allows long coverage labels to wrap. Comfortable mode keeps its previous spacing. In a Chromium demo with default columns, 150 of 200 compact file rows measured 28 px and the other 50 measured 41–45 px. Compact resource rows measured 43–63 px compared with 102 px in comfortable mode. Expanded evidence, touch controls and the selected columns can change these heights. [Row measurements and image checks](engineering/evidence/2026-12-22-remediation.json)

The API still enforces the full serialized run summary budget before reading the inventory aggregate and legacy item estimate. A PostgreSQL regression case with 60 KB of unrelated diagnostics reduced the projected JSON by over 50×. The database still evaluates the full admission query. These checks do not establish a general latency improvement or supersede earlier timing results.

## Runtime switches and static checks

| Setting | Default | Reversible effect |
|---|---|---|
| `VITE_CODE_PREFETCH` | `true` | Set `false` to disable speculative navigation-intent code prefetch; requested-route loading remains |
| `VITE_REFERENCE_QUERY_REUSE` | `true` | Set `false` to disable descriptive reference snapshots/coalescing |
| `STATIC_ASSET_GZIP` | `on` | Set `off` to disable compression of public `/assets/` JS/CSS |

Boolean switches accept only `true`/`false`; gzip accepts only `on`/`off`. Set them in protected deployment configuration and recreate the UI service through the normal deployment workflow. Runtime config contains no secrets. Shell/runtime/startup files revalidate; missing assets return 404. Compression never applies to authenticated API proxy bodies. Assets retain security headers and `Vary: Accept-Encoding`, including 304 responses. The configured Nginx header inheritance requires at least 1.29.3; see [Nginx's directive contract](https://nginx.org/en/docs/http/ngx_http_headers_module.html#add_header_inherit).

Run `scripts/check-ui-static-delivery.sh <full-running-ui-container-id>` against an isolated UI to verify actual encoding/round-trip bytes, security headers, cache/ETag/Vary behavior, shell revalidation, missing assets and distributed notices. For an intentionally uncompressed UI use `STATIC_ASSET_GZIP=off scripts/check-ui-static-delivery.sh <id>`. The wrapper uses pinned Node 26.15.1 inside that container's network namespace and requests only public files; it requires no gateway ports, credentials or API reads. CI/release source and published-image stack gates retain the JSON results and fail on an invalid contract. Local validation does not start or alter an existing deployment.

The Docker build requires the exact package lock and `npm ci`; a missing lock fails. React/DOM 19.3.1, Tailwind 4.3.5, Router 7.18.8, Vite 8.4.4, TypeScript 7.1.2 and current test tooling were migrated together. Bundled JavaScript notices are served at `/third-party-licenses.txt`; Tailwind's complete MIT text is at `/third-party-css-licenses.txt`. These notice files are tested as actual files rather than SPA fallback. Exact distribution/license obligations still follow the release evidence.

## Measured effects and limits

December 20 browser measurements use a private pre-change UI image and updated Nginx images with a fixed 80 ms synthetic API. No request interception disabled HTTP caching. Critical-content readiness has three observations per route/cache mode, not a p95/SLO sample. The current entry is 309,558 B versus 391,849 B (about 21% smaller raw); maintained React/Tailwind majors were accepted despite missing the original 30% entry hypothesis. CSS grows to 241,777 B from 203,160 B, and some routes use more chunks.

| Route | Cold asset transfer, before → after | Cold content-ready median, before → after |
|---|---:|---:|
| Dashboard | 595,609 → 145,833 B | 329 → 350 ms |
| Inventory | 744,547 → 174,650 B | 233 → 239 ms |
| Run | 738,256 → 170,816 B | 337 → 262 ms |
| Settings | 595,609 → 130,296 B | 322 → 345 ms |

Warm asset transfer is zero in both variants; warm content-ready medians are broadly similar. Asset transfer includes browser header accounting and differs from build gzip estimates. A measured initial settings/Suspense regression near 850 ms was fixed before acceptance. The remaining small cold-readiness cost and increased request counts are recorded tradeoffs; byte reductions alone are not a latency guarantee. Filter changes reduce dashboard requests from four to one; startup reads decrease by removing duplicate identity/activity reads.

Actual automated engines are Chromium 159, Firefox 159 and WebKit 27.2; WebKit automation is not native Safari certification. Desktop/mobile/dark visual checks found no updated axe violations in 16 scoped cases; no document overflow in the checked layouts. This is not WCAG conformance or assistive-technology certification. Upstream minimums combine [Tailwind v4 compatibility](https://tailwindcss.com/docs/compatibility) and [Vite's build targets](https://vite.dev/guide/build.html#browser-compatibility): Chrome/Edge 111, Firefox 128, Safari 16.4; the product has not been tested on every minimum release. No legacy-browser polyfill bundle was added.

[Implementation evidence](engineering/evidence/2026-12-20-ui-performance.json) distinguishes the final 234-test suite/static/runtime/workflow proofs from the earlier healthy-route three-engine timing/visual campaign. Backend SQL/concurrency, LCP/event timing and final cross-feature performance validation remain separate ledger items; these browser fixture numbers are not real backend latency or supported production capacity.


## Inventory and run processing boundaries

Inventory separates typed DTO/query serialization, bounded listing/facet controllers and typed table rendering. The page retains URL/filter editing, saved-view mutations, current role checks, native CSV admission and scroll ownership. RUN separates hierarchical browsing, independent search and diagnostics controllers from typed panels; its page retains lifecycle metadata/polling, comparison creation and evidence-panel IDs. These are in-process UI modules with no new framework, dependency, API shape or authority cache.

Each collection holds a bounded current page. Inventory permits 200 rows and 100 facets; RUN permits 100 endpoints, 200 resources/items/search rows and 50 diagnostics. Cursors are at most 8,192 characters and history retains at most 100 pages. Repeated/visited cursors stop further navigation with visible first-page recovery and a warning that further records may exist. Project/run/filter/session-generation changes reset cursors before fetch; obsolete success/error/ignored-abort callbacks cannot republish another scope. Current private denial withdraws sibling context and actions until an explicit fresh retry. Facet lower-bound and connection-observation meanings are preserved.

A canonical project lookup 404 means the project is missing and withdraws inventory; an individual saved-view mutation 404 leaves project inventory usable. RUN diff 404 is ambiguous because current and explicit-baseline lookups share the same error. Only an explicit-baseline 404 triggers one bounded, same-epoch/signal canonical current-run check. A freshly confirmed matching current run retains manual baseline selection; current 401/403/404 withdraws, obsolete proof is ignored and transient failed proof declares uncertainty with creation disabled. A diff 404 without an explicit baseline withdraws the current run.

The final owner source scopes have independent reviews: inventory eleven paths with 346 full/58 focused tests and RUN sixteen paths with 52 focused tests/typecheck. Their private baselines differ, so those suite totals are not additive. Root's coherent Node 26.15.1 gate passes 448 tests/60 files, zero skips, plus typecheck; 191 clean build inputs and 46 application-dist files match the served runtime. Fourteen runtime-configuration cases and actual isolated Nginx public static-delivery checks also pass. Final application-browser/backend, production-smoke and matched performance gates remain separate.

The RUN route chunk grew from 82,829 raw/18,076 gzip bytes to 93,090/21,577 in the final owner v2 build: **+10,261 raw/+3,501 gzip**. Earlier reviewed v1 growth was **+9,380 raw/+3,292 gzip** (92,209/21,368); it remains historical. This is the cost of the processing/admission/validation boundaries, not a latency improvement or a bundle-budget pass. See [exact 27 paths, freezes, tests, corrected negative proofs and limits](engineering/evidence/2026-12-21-ui-boundaries.json).
