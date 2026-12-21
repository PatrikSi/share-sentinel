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

Profiles contain a JSON manifest and sanitized NDJSON in private 0700 directories/0600 files. Per run: 5000 rows, 20 MiB including reserved metadata, 8 KiB per sample, seven-day retention. Methods/templates/scenarios, finite numeric observations, package/source hashes and SQL fingerprints/plans are allowlisted. No cookies, credentials, raw URLs/query values, real paths, bodies, SQL parameters or predicate expressions are written. Search uses the real `/projects/{project_id}/inventory/items` template plus `scenario: search`. Pool/SQL instrumentation preserves dialect initialization. Legacy SQL counters/totals cover successful statements. The additive attempted/failed dimensions described below include observed failed cursor execution time; neither is a complete database cost breakdown.

An initial `in_progress` manifest makes failed or killed runs identifiable and eligible for retention; only successfully finalized runs become `complete`. Omitted samples are counted. Cleanup lazily inspects at most 1000 parent entries and four entries per candidate directory, removes only expired managed pairs, and rejects symlinks/unexpected files. It does not recursively delete an arbitrary output directory. Keep raw synthetic browser traces/HAR private; publish reviewed summaries only.

Historical profiles used a logical `/items/search` label and a floor-based small-cohort percentile. The evidence derives real-template/nearest-rank summaries from retained raw samples without rewriting those originals. Earlier harness runs with incorrect pool replacement or shared login identities were rejected, not reported as product failures or passes. The actual harness execution rechecks dialect initialization; regression tests cover privacy, byte/row/retention bounds, interrupted profiles and nearest-rank percentiles. The bounded dense/worker follow-up below adds RSS, queue-age and aggregate/history observations. Browser and final cross-feature gates retain their own evidence and limits; this SQL increment alone does not declare them complete.

## Browser loading and interaction profiling

The separate [browser profiler](../scripts/browser-profiling/README.md) runs only against already prepared local immutable UI images and its own fixed-delay synthetic API. It publishes no host port and accepts no application URL or credential. Source, image and environment identities, support/censoring markers, semantic readiness, pre-input LCP, public-asset byte estimates, request counts and one trusted-key interaction are recorded in the bounded private format. The launcher fails on interruption, missing observations, observer overflow or unverifiable resource cleanup. Use its explicit preview, smoke and opt-in cohort commands before interpreting a comparison.

The [original three-image cohort](engineering/evidence/2026-12-20-browser-cohort.json) contains 324 document and 324 interaction observations across six routes, Chromium/Firefox/WebKit, cold contexts and warm new-document navigation. Each condition has only three observations. Its historical/performance/current image revisions are `524304d`, `26f9e02` and `70eaaa2`; the last predates the final identity and module-extraction work. All 648 rows were retained with no failures or omissions. The [tool validation evidence](engineering/evidence/2026-12-20-browser-profiling.json) distinguishes that original harness from the subsequently promoted reproducible tool and its independent final-source smoke/negative checks.

Cold Chromium public-asset transfer estimates fall from about596kB to129kB on login, and745kB to176kB on inventory. These browser-reported byte estimates are not packet capture or a latency result. The dashboard filter issues one fresh API request instead of four; a complete inventory document issues nine instead of ten. Full-document and earlier SPA-only request counts cover different lifecycles and must not be mixed.

Observed settled-readiness medians do not improve uniformly: cold Chromium dashboard changes422→356ms, inventory455→457ms and Findings339→357ms. The provisional five-percent p95 hypothesis is **not uniformly met**: cold Firefox comparison464→507ms, WebKit comparison577→625ms and Chromium Findings342→368ms are recorded misses. At n3, empirical nearest-rank p95 is simply the maximum. Keep these misses visible and repeat the same six routes plus the affected routes on final integrated images; do not relabel an added quiet window or changed readiness contract as an improvement. Shared-host interference, fixed80ms API responses and small DOMs prevent production/SLO or statistical-confidence claims.

LCP is captured before input and describes that document; it is not SPA readiness. EventTiming uses a16ms threshold with observed/censored counts and does not estimate INP. Long Tasks is supported only by Chromium in this cohort; other engines retain null rather than zero. Unsupported metrics, small samples and image/source declarations remain explicit limitations. No URL, cookie, event target, body, raw HAR, screenshot or browser trace is persisted by the tool. Final backend/browser integration, dense evidence/history/aggregate skew and worker RSS/queue-age measurements remain separate gates.

## Dense evidence and worker cohort

The bounded December20 follow-up leaves the existing million-row fixture unchanged and creates separate owned small databases. The API fixture contains50 retained runs,19,800 items,1,098 resources,100 assessments,100,000 normalized permission entries and5,000 principals. Each run has200 long extension keys. This deliberately exercises dense permission storage, a50-run response with large summaries, extension aggregation and populated provider search fields; it does not represent every permission/identity/provider shape or the2048-extension maximum.

Each API version completed468 ASGI requests at1/5/20 distinct readers and three repetitions, with no non-2xx or omitted samples. The earlier C5 snapshot and pre-extraction current snapshot had the same maximum query counts:7 for the50-run list,9 for statistics,7 for extensions,6 for search and16 for a100-entry permission page. The final coherent API service snapshot also completed468 requests. The final full-cohort20-reader p95 observations range478–1097ms; differing feature/auth revisions and short shared-host samples prevent attributing those differences to one SQL expression or declaring a production latency target.

The first final20-reader search p95 was1096.660ms versus619.984ms before extraction, so that miss was retained and followed by a seeded alternating repeat. The repeat uses only search/statistics/extensions, one repetition at1/5/20 readers, three version pairs (final/pre, pre/final, final/pre; seed20261220),468 further requests, all HTTP200 with no omissions. Workload mix differs from the original full cohort; neither replaces the other.

| Targeted20-reader p95 (60 requests per version/route) | Before extraction | Final services |
|---|---:|---:|
| Search |771.932ms|824.870ms|
| Statistics |849.546ms|788.711ms|
| Extensions |947.197ms|865.538ms|

Search retains the same six queries and exact SQL fingerprint set in every round. The pooled search result is6.9percent slower; paired round directions differ (769.983→814.970ms,835.172→736.709ms,639.337→854.217ms). The original larger gap is not reproduced at that magnitude, but a blanket five-percent improvement hypothesis is still not met. The serialized-byte guard is required for truthful admission and has database decompression cost. These short mixed results do not isolate causality or establish deployment latency budgets. Keep the observed miss and repeat in the target deployment before setting a performance acceptance budget.

The fixture exposed a scope-byte defect:50 legitimate summaries use75,584 compressed PostgreSQL bytes but2,349,758 serialized JSON bytes. A lowered100,000-byte cap admitted the compressed size and executed one whole-summary hydration. The corrected admission counts `octet_length(CAST(summary AS varchar))`; the same request rejects the lowered limit, returns explicit unavailable aggregate coverage, and performs zero whole-summary hydration queries. It still spends database time decompressing and serializing JSON to calculate admission. The32MiB default is a serialized JSON estimate, not a bound on Python object overhead or all database work.

The worker pair runs the frozen E5 and extracted D1 processors in fresh Linux child processes, each inside the parent benchmark container's two-CPU/twoGiB/128-PID limits. Each side ingests three10k and three50k schema-v1 SMB-like artifacts through a real owned Redis stream and the real `process_job`, using separate disposable databases actually migrated to0026. All six input SHA256 pairs match byte-for-byte, all12 runs finish with exact item/resource/endpoint counts, zero errors, one policy snapshot and one completion audit per run; each owned stream has zero pending messages after ACK. These are happy ingestions; the separate native D1 crash proofs cover recovery.

Observed Linux child RSS high-water marks were about96.8–99.9MiB in these cases. E5 process durations were1.84–1.89seconds for10k and5.92–6.05seconds for50k; D1 observations were1.82–1.99seconds and5.79–6.14seconds respectively. Parent20ms RSS samples may miss short peaks; `RUSAGE_SELF` captures the child high-water mark including imports. Neither includes PostgreSQL/Redis/parent memory or every dense permission/identity batch. These short measurements show no blanket percentage pass/fail and establish no production throughput or memory ceiling.

Queue age here is measured from the actual Redis stream ID server timestamp to the first owned `XREADGROUP` return, and separately to the first committed `INGESTING` transition. Every sample deliberately holds the message250ms before starting a fresh child; observed dispatch ages around0.93–0.99seconds include that hold and imports. Run age is database `created_at` to dispatch and also includes artifact preparation. This is observable cold-process dispatch, not a continuously running worker, overload/backlog/fairness test or a queue freshness SLO.

### Repeating the bounded cases

Use `scripts/benchmark-skew.py` in a private Linux container with the reviewed union of API and worker development locks. Keep twoCPU/twoGiB/128-PID caps, an external hard deadline, explicit loopback `BENCHMARK_DATABASE_URL` and `BENCHMARK_REDIS_URL` without query/fragment options, and a fresh `ss_benchmark_*` database. Apply current migrations to that new disposable database before seeding; the helper does not create, migrate, reset or drop databases. Configure migration settings with `_env_file=None` as the benchmark helper does, rather than inheriting deployment configuration. Never reuse deployment volumes or a database containing real data.

Supply the reviewed mounted API/worker Python tree SHA256 with `--expected-tree-sha256`; the tool verifies it before importing the measured component and records before/after hashes. The tree hash covers each sorted `app/**/*.py` (API) or `worker/**/*.py` path relative to the supplied package root, a NUL byte, its contents and another NUL byte. `--revision` identifies the parent commit; retain the overlay manifest for an uncommitted candidate.

```bash
python scripts/benchmark-skew.py seed --application-root "$SOURCE/api" --output "$PRIVATE_PROFILES" --revision "$REVISION" --expected-tree-sha256 "$APP_TREE"
python scripts/benchmark-skew.py measure --application-root "$SOURCE/api" --output "$PRIVATE_PROFILES" --revision "$REVISION" --expected-tree-sha256 "$APP_TREE"
python scripts/benchmark-skew.py worker --application-root "$SOURCE/api" --worker-root "$SOURCE/worker" --output "$PRIVATE_PROFILES" --revision "$REVISION" --expected-tree-sha256 "$WORKER_TREE"
```

Worker subprocesses receive only the OS `PATH`/`HOME`/`TMPDIR`, a controlled bytecode flag and explicit validated benchmark database/Redis URLs. Both worker-global `DATABASE_URL`/`REDIS_URL` are bound to those owned URLs before worker import, including direct internal-child invocation; parent application, SMTP, OIDC, proxy and credential settings are not forwarded. Network-free canary tests verify that boundary. Diagnostic output descriptors close even when process creation fails. These launcher-safety corrections do not change the recorded SQL/workload/worker algorithms or relabel earlier timing observations.

Worker pairs require separate fresh databases: synthetic UUIDs and the artifact clock are deterministic so both sides receive identical input bytes. Worker preflight rejects a populated database or missing policy runtime marker before creating work; it never resets one. The fixed artifact clock is synthetic and provides no claim of provider observation freshness. Default three repetitions can be reduced to1–3; `--cohort search-aggregate` selects the fixed three-operation matched cohort. The worker admits work only within `--max-seconds` and bounds each owned child by the remaining budget or180seconds; an outer container deadline remains required. Only the tool's unguessable stream is deleted; the database is retained for review. Input artifacts use a temporary private sibling directory, outside the20MiB profile budget, and are removed after the process exits. An abnormal failure can leave a bounded private diagnostic log outside the managed profile pairs; review and remove that synthetic scratch material separately.

The common profile format keeps its existing successful-only `sql_queries`, `sql_total_ms` and `pool_wait_ms` meanings. New attempt/failure dimensions count cursor failures observed after `before_cursor_execute`, and pool acquisition failures including connection creation. The native negative control observed one actual PostgreSQL20ms statement timeout plus one successful statement: two attempts with attempted time equal to successful plus failed cursor time. Driver initialization, failures before cursor execution, result fetching, ORM work and transaction work are not a complete database cost breakdown. Raw SQL/parameters/errors remain absent from profile samples. The strict `worker:ingest`/`JOB` marker denotes a synthetic job operation, not an HTTP endpoint; worker outcomes carry no invented HTTP status.

The C1 readiness result is verified only for these bounded local API/worker cases. Deployment-specific browser/network latency, maximum allowed aggregate/permission/identity shapes, sustained arrivals and backlog recovery, database/WAL/storage saturation, provider collection limits and long-running worker memory remain separate validation gates. Historical profiles remain unchanged, and rejected harness/seed attempts are not product failures or successful profiles.

The URL guards reject query options that could override the admitted host or database in driver connection arguments, and Redis query/fragments. A read-only native dialect probe showed that a loopback-looking PostgreSQL URL with `?host=…&dbname=…` would otherwise select the overridden targets; no connection was attempted. This validation-only follow-up does not alter the canonical URLs or earlier measured workloads. The final worker heartbeat security change is also separate from the recorded E5/D1 performance pair; those observations are not relabelled as a new final-worker capacity result.

The parent seeder/ASGI profiler also clears inherited configuration after URL admission, before application settings or driver setup. Its allowlist is OS basics, the two validated benchmark URLs and the bytecode flag; libpq `PGHOSTADDR`/service defaults, application credentials and proxy variables cannot select a different connection target. The positive canary case covers this parent boundary as well as the separate worker child boundary.


## December21 final matched browser cohort

The unchanged committed browser profiler compared the historical UI, pre-finalE3 UI and final integratedD1/E5 UI against the same fixed80ms synthetic API. All648 rows (324documents/324interactions; three engines, six routes, cold/warm, three repetitions) completed with zero route/HTTP/JavaScript failures or omitted observations. An explicitly reserved quiet window began after other browser preparation stopped; all owned containers and the internal network were removed. The [complete final cohort evidence](engineering/evidence/2026-12-21-final-browser-cohort.json) retains all108 navigation and108 interaction group summaries, paired comparisons, source/image fingerprints, support/censoring and separate root raw-sample validation. Original December20 profiles remain unchanged.

Cold encoded static-body bytes below are medians over nine documents per route (three samples per engine). They are browser ResourceTiming estimates, distinct from transfer bytes and packet captures. Warm public asset transfer remains zero in this fixture; authenticated API requests are made again with private,no-store semantics.

| Route | Historical encoded bytes | Pre-finalE3 | Final integrated |
|---|---:|---:|---:|
| login | 595009 | 128674 | 129125 |
| dashboard | 595009 | 144678 | 145144 |
| inventory | 742447 | 173774 | 177195 |
| run | 736156 | 170138 | 175135 |
| findings | 636381 | 148872 | 149380 |
| comparison | 670360 | 158171 | 158663 |

The initial uniform fivepercent route-tail hypothesis is **not met**:6of36 final-versus-historical settled nearest-rankp95 observations exceed5percent, and3of36 exceed it against pre-finalE3. At three observations,p95 is simply the maximum. The largest observed increases are Chromiumloginwarm215.3→232ms (+7.757percent) against historical and WebKitcomparisoncold563→615ms (+9.236percent) against pre-final. These small samples do not establish population tail latency, statistical confidence, INP, anSLO or deployment capacity. All positive and negative comparisons remain in the evidence; lower static bytes do not imply uniformly faster content readiness.

Other observed maxima (nearest-rankp95 at n3) also rise: Firefox run warm visible readiness261→381ms against historical, and Firefox dashboard cold315→410ms against pre-final. Chromium login warm input-to-settled maximum rises25→39.5ms against pre-final. Their corresponding medians are258→275ms,298→307ms and24.4→24.9ms. All visible, settled, LCP and interaction pairs are retained; the settled-only misses above do not clear those other metrics. Dashboard filtering still makes one request versus four historically in every measured interaction. Investigate these timing differences on representative workloads before setting or claiming a latency budget.

Chromium/Firefox/WebKit advertiseLCP andEventTiming support here; only Chromium advertisesLongTasks. EventTiming observed/censored totals are67/41,11/97 and64/44 respectively, with a16ms threshold. Missing/censored events and unsupported task observations remain null, never zero latency. The harness is unchanged, uses Playwright/core1.65.1 and enginesChromium159/Firefox159/WebKit27.2, and has twoCPU/twoGiB browser limits. Its single sequential user, tiny payloads and automation/quiet-window overhead do not replace the real-backend feature workflows, large-dataAPI/worker tests or intended-deployment acceptance.
