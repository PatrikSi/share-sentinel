# Coverage history and evidence reports

Use **Sources → Collection history** to review what a recurring source actually collected before interpreting a change. History shows retained, source-linked runs, recorded coverage dimensions, observed inventory, and collection issues separately from connection observations. **Changes** provides source search and a link back to this history.

## Compare evidence over time

1. Open a source's collection history. Expand coverage reasons and context when counts decline or dimensions become incomplete.
2. Select a baseline and current run. Operators and administrators can create or reopen a comparison after both runs finish ingestion. A completed ingest can contain a partial collection.
3. Review baseline/current coverage and observed count differences before interpreting materialized resource or item changes.
4. Inspect resource field differences, then drill into that resource's item changes. Item details show recorded before/after metadata and evidence fingerprints, with links into the corresponding retained run and resource.

An observed count change of `−500` means 500 fewer inventory rows were collected. It does not establish 500 deletions or access revocations. Stored structural, content, identity, and permission/capability evidence determines which conclusions are supported. Legacy algorithms, incomplete coverage, and missing evidence remain explicit. A changed permission fingerprint does not reconstruct an ACL or calculate effective rights.

History is limited by source association and retention. A run usually becomes associated with a source near terminal ingestion; unassociated attempts and deleted runs are absent. A different assessed identity or collection scope can register as a different source. Dates are labeled **run creation**, not collection completion. Missing historical declarations remain unknown; current source settings are not substituted for them.

## Download evidence

Finding details and completed comparisons offer **Download JSON** and **Download HTML (printable)**. Open downloaded HTML in a browser to print it or save it as PDF. Reports are generated on the server independently of the current table page, search, and filters.

Each download captures its own read-only PostgreSQL repeatable-read snapshot with a report ID, schema version, generation time, subject/project identifiers, retained run coverage, and artifact SHA-256 where available. Finding reports include current lifecycle state/revision, immutable occurrence evidence, and public lifecycle activity. Comparison reports include stored compatibility and bounded resource/item before/after evidence. HTML starts with analyst-readable facts and retains structured evidence appendices.

| Section | Maximum included rows |
| --- | ---: |
| Comparison resource changes | 200 |
| Comparison item changes | 1,000 |
| Finding occurrences | 100 |
| Public finding lifecycle entries | 100 |
| Referenced runs | 100 |

Changes are ordered by stored impact and ID; occurrences and activity are newest first. Sections are bounded independently, so an item can reference a resource-change row outside the resource excerpt. Manifests disclose included, omitted, unavailable, and available counts, with reasons. Byte and nested-evidence limits can further reduce the excerpt. Primary evidence above 256 KiB is rejected; supporting rows above 128 KiB are omitted explicitly. JSON and HTML response ceilings are 4 MiB and 8 MiB.

Report completeness is separate from collection confidence. A complete report within its scope can describe an incomplete collection. Deleted references cannot be reconstructed. Separately downloaded HTML and JSON can capture different finding revisions; use each file's report ID and timestamp.

## Access and recovery

Reports require viewer access and the underlying evidence scopes. They exclude raw artifacts, filesystem storage keys, collector commands, and private request/token audit context. Imported values are escaped in HTML, which contains no scripts or external resources. Files still contain the infrastructure and identity evidence intentionally shared by the operator.

Generation shares inventory-export rate/concurrency configuration, with a separate distributed admission namespace and at most four concurrent report leases. Database statements have a bounded timeout. Capacity or dependency failures return a retryable error; oversized primary evidence directs users to paginated investigation. The audit event `EVIDENCE_REPORT_GENERATED` records generation, not client delivery. A retried download produces a new report ID.

No migration, worker change, collector change, or new service is required. Retained data benefits after deploying API and UI together. See the [API reference](./reference/api.md) and [design decision](./adr/0013-retained-coverage-history-and-evidence-reports.md).
