# Performance profiling and inventory query rollout

The December 20 SQL work removes a measured run-list N+1 and changes free-text item search into four independently bounded candidate branches. Each branch includes the full project, run, ordinary-filter and descending-ID cursor scope before its page limit. Deduplication happens before the final page. The API still authorizes and audits each request. Responses, counts, unknown coverage and cursor semantics are preserved; exports use their existing separately authorized reader.

Run payloads are built before committing the read audit, then returned only after that commit succeeds. SQLAlchemy's production session expires ORM instances on commit; previously a 50-run response reloaded 50 rows. The native regression uses production-equivalent expiry and fails on the previous serialization order (12 queries for 5 runs versus 57 for 50); the candidate does not grow per returned run.

## Observed query results and costs

Each historical comparison executes 2106 real authentication/SQL/serialization samples with an ASGI client: three repetitions, synthetic 10k/100k/1m latest-item projects, 50 retained runs each, 1/5/20 distinct readers. PostgreSQL 19 has two CPUs/twoGiB; API benchmark processes in these three historical comparisons have no separate CPU/memory quota on the shared 24-logical-CPU host. Both sides use the same locked candidate Python 3.15 dependencies. These short shared-host observations include neither real HTTP/browser latency nor a production capacity/SLO claim. Some other local integration work overlapped the baseline; treat the plans/query counts as causal evidence and latency as observations requiring deployment-specific repetition.

| Million-item search | Baseline | Branches only | Branches plus provider index |
|---|---:|---:|---:|
| 1 reader p50, 3 samples | 2265ms | 844ms | 78ms |
| 5 readers p95, 15 samples | 7227ms | 3871ms | 199ms |
| 20 readers p95, 60 samples | 30295ms | 13676ms | 844ms |
| Non-2xx at 20 readers | 15 statement-timeout 503s | 0 | 0 |

The 50-run page drops 57 SQL queries to 7. The main plan's sparse-provider branch previously scanned null metadata; the partial expression GIN index excludes those rows and occupies 16 KiB in that SMB-like 1.11m-item fixture. It indexes the concatenated provider item ID, parent ID and URL, retaining the original per-field predicate to reject cross-field-only matches.

The index has a real write/storage cost for dense provider data. Three separate 50k-row regular-table microprobes with populated synthetic provider fields observed median inserts 0.127→0.704seconds, 10k updates 0.046→0.187seconds and 9,445,376 additional index bytes per table (about 9 MiB). Those stripped-down tables exaggerate the proportion relative to a complete ingest and do **not** establish worker throughput. Rare lookup improves; broad and short patterns are not uniformly faster. Measure actual provider density, ingestion duration, storage, WAL and latency before deployment. An index is not free merely because the sparse fixture is small.

## Rollout and rollback

`API_INVENTORY_SEARCH_BRANCHES=true` selects the bounded query. Set it to `false` and recreate only the API to restore the previous 13-field OR query while preserving all normal filters, authorization and keyset handling. Both modes have native paging/isolation controls. This switch does not remove index maintenance costs.

Migration `0025_inventory_search_index` builds concurrently, verifies the exact expression/predicate/operator class and single key, and repairs an interrupted invalid build. Its quote-aware definition guard preserves spaces inside SQL literals. Existing unexpected definitions fail explicitly. A real cancelled concurrent build left an invalid index; the migration rebuilt it and repeat upgrade remained valid. Budget disk/IO and inspect failed concurrent builds before proceeding.

For a separately reviewed index rollback, an operator can run `DROP INDEX CONCURRENTLY IF EXISTS public.ix_items_provider_text_trgm` outside a transaction, after verifying the intended database/schema. The branched query remains correct without this index. Do not downgrade through later feature migrations merely to remove an index. To rebuild, use the exact `CREATE_SQL` definition in the migration under the same concurrent-build procedure; do not mark a migration complete to conceal a failed index. No deployment is changed automatically.

## Bounded private profiling

`scripts/benchmark-app.py` is a synthetic-only harness. It refuses PostgreSQL databases without an explicit `ss_benchmark_*` name and loopback host, requires a loopback disposable Redis, and constructs settings with `_env_file=None`. It never reads the repository environment file. Use a private isolated checkout/container, an empty dedicated database migrated to the candidate revision, and a private output directory. Set `BENCHMARK_DATABASE_URL` and `BENCHMARK_REDIS_URL` in that disposable environment; never point them at deployment resources.

Run with the locked API Python environment:

``` bash
python scripts/benchmark-app.py seed --revision SOURCE_COMMIT --output /private/profiles
python scripts/benchmark-app.py measure --revision SOURCE_COMMIT --output /private/profiles
python scripts/benchmark-app.py prune --revision SOURCE_COMMIT --output /private/profiles
```

Seeding refuses nonempty product tables and uses bounded 10k inserts. Measurement checks the seed marker, synthetic identities/dataset envelope and actual Python source tree hash;`--revision` names the parent commit when testing a reviewed uncommitted candidate, so retain its file manifest too. Default three repetitions can be changed to 1–10. At most 20 readers issue the fixed nine operations. Default `--max-seconds 600` stops admitting samples after its budget; in-flight database connect/statement/lock timeouts still apply. Use an external container deadline and explicit CPU/memory/PID limits for a hard campaign bound. SQL/connection-acquisition timings include driver/connection creation; acquisition is not isolated pool queue wait.

Profiles contain a JSON manifest and sanitized NDJSON in private 0700 directories/0600 files. Per run: 5000 rows, 20 MiB including reserved metadata, 8 KiB per sample, seven-day retention. Methods/templates/scenarios, finite numeric observations, package/source hashes and SQL fingerprints/plans are allowlisted. No cookies, credentials, raw URLs/query values, real paths, bodies, SQL parameters or predicate expressions are written. Search uses the real `/projects/{project_id}/inventory/items` template plus `scenario: search`. Pool/SQL instrumentation preserves dialect initialization. SQL counters/totals currently cover successful statements; failed statement time remains in total request duration, so those SQL totals are not a complete failed-request cost breakdown.

An initial `in_progress` manifest makes failed or killed runs identifiable and eligible for retention; only successfully finalized runs become `complete`. Omitted samples are counted. Cleanup lazily inspects at most 1000 parent entries and four entries per candidate directory, removes only expired managed pairs, and rejects symlinks/unexpected files. It does not recursively delete an arbitrary output directory. Keep raw synthetic browser traces/HAR private; publish reviewed summaries only.

Historical profiles used a logical `/items/search` label and a floor-based small-cohort percentile. The evidence derives real-template/nearest-rank summaries from retained raw samples without rewriting those originals. Earlier harness runs with incorrect pool replacement or shared login identities were rejected, not reported as product failures or passes. The actual harness execution rechecks dialect initialization; regression tests cover privacy, byte/row/retention bounds, interrupted profiles and nearest-rank percentiles. Browser LCP/interaction, worker RSS/queue age, large-aggregate/provider/history skew and final cross-feature repetition remain separate C1 programme gates; this SQL increment does not declare them complete.

## Browser loading and interaction profiling

The separate [browser profiler](../scripts/browser-profiling/README.md) runs only against already prepared local immutable UI images and its own fixed-delay synthetic API. It publishes no host port and accepts no application URL or credential. Source, image and environment identities, support/censoring markers, semantic readiness, pre-input LCP, public-asset byte estimates, request counts and one trusted-key interaction are recorded in the bounded private format. The launcher fails on interruption, missing observations, observer overflow or unverifiable resource cleanup. Use its explicit preview, smoke and opt-in cohort commands before interpreting a comparison.

The [original three-image cohort](engineering/evidence/2026-12-20-browser-cohort.json) contains 324 document and 324 interaction observations across six routes, Chromium/Firefox/WebKit, cold contexts and warm new-document navigation. Each condition has only three observations. Its historical/performance/current image revisions are `524304d`, `26f9e02` and `70eaaa2`; the last predates the final identity and module-extraction work. All 648 rows were retained with no failures or omissions. The [tool validation evidence](engineering/evidence/2026-12-20-browser-profiling.json) distinguishes that original harness from the subsequently promoted reproducible tool and its independent final-source smoke/negative checks.

Cold Chromium public-asset transfer estimates fall from about596kB to129kB on login, and745kB to176kB on inventory. These browser-reported byte estimates are not packet capture or a latency result. The dashboard filter issues one fresh API request instead of four; a complete inventory document issues nine instead of ten. Full-document and earlier SPA-only request counts cover different lifecycles and must not be mixed.

Observed settled-readiness medians do not improve uniformly: cold Chromium dashboard changes422→356ms, inventory455→457ms and Findings339→357ms. The provisional five-percent p95 hypothesis is **not uniformly met**: cold Firefox comparison464→507ms, WebKit comparison577→625ms and Chromium Findings342→368ms are recorded misses. At n3, empirical nearest-rank p95 is simply the maximum. Keep these misses visible and repeat the same six routes plus the affected routes on final integrated images; do not relabel an added quiet window or changed readiness contract as an improvement. Shared-host interference, fixed80ms API responses and small DOMs prevent production/SLO or statistical-confidence claims.

LCP is captured before input and describes that document; it is not SPA readiness. EventTiming uses a16ms threshold with observed/censored counts and does not estimate INP. Long Tasks is supported only by Chromium in this cohort; other engines retain null rather than zero. Unsupported metrics, small samples and image/source declarations remain explicit limitations. No URL, cookie, event target, body, raw HAR, screenshot or browser trace is persisted by the tool. Final backend/browser integration, dense evidence/history/aggregate skew and worker RSS/queue-age measurements remain separate gates.
