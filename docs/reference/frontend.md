# Frontend reference

The UI is a single-page app built with React and Vite. It keeps most work centered around one active project so people can move between the dashboard, inventory, import flow, and run review without reselecting context on every page.

## Route map

- `/` login and optional self-registration
- `/projects` dashboard
- `/projects/:projectId/overview` project overview
- `/projects/:projectId/findings` monitoring findings queue
- `/projects/:projectId/import` run creation and artifact upload
- `/projects/:projectId/inventory` project inventory
- `/projects/:projectId/changes` comparison history
- `/projects/:projectId/comparisons/:comparisonId` resource and item change investigation
- `/projects/:projectId/sources` collection-source health and configuration
- `/projects/:projectId/runs/:runId` run explorer
- `/account` current-user account settings
- `/settings/general`
- `/settings/users`
- `/settings/users/:userId`
- `/settings/projects`
- `/settings/projects/:projectId`
- `/settings/tokens`
- `/settings/audit`

Legacy redirects that still exist:

- `/settings/overview` -> `/settings/general`
- `/settings/iam` -> `/settings/users`
- `/settings/rbac` -> `/settings/users`
- `/settings/api-tokens` -> `/settings/tokens`
- `/settings/audit-logs` -> `/settings/audit`
- `/admin` -> `/settings/users`

## Navigation model

- The compact top bar keeps Projects, authorized Settings, account, theme, and sign-out actions available.
- A condensed bottom navigation preserves the same primary destinations on narrow screens.
- Project context stays visible across `/projects/*`; a stable `Overview`, `Findings`, `Inventory`, `Changes`, and `Sources` workspace navigation keeps investigation context available while project creation and switching remain in the top bar.
- Switching projects preserves portable inventory filters but drops the old project's run IDs.
- Settings uses a dedicated sidebar with `General`, `Users`, `Projects`, `API Tokens`, and `Audit Log`.

## Login and account entry

- sign-in form first
- optional registration toggle when self-registration is enabled
- password policy hints shown during registration
- successful login lands on the dashboard
- deep links are preserved through the `next` query parameter

Changing a password or revoking all sessions also revokes the current browser session. Confirmed success returns to sign-in with a fixed confirmation message. Failed or ambiguous mutations retain error guidance rather than claiming the operation was rolled back. Browser theme storage is optional.

Requests belong to the authentication generation that started them. Late responses from a previous login cannot refresh/replay an operation or replace the current session after logout or another sign-in.

## Dashboard

The dashboard is the project landing page after login.

Key pieces:

- project-scoped stat tiles
- latest run summary
- next-action card
- run queue with search and status filters
- file-type chips
- quick links into inventory, import, run review, and issue review

Run cards show collection issues separately from a neutral connection-observation count. Each count opens the corresponding filtered diagnostics view. Counts describe stored observations, not unique hosts, and preserve collection coverage limitations.

## Import flow

Selecting or dropping files starts a sequential upload queue automatically. Each file creates a separate run named after its full filename, including the format/compression suffix. A batch always uses individual filenames; a single-file name override and a shared description are available under optional run details.

Current behavior:

- multi-file selection and drag-and-drop for JSON, NDJSON, JSONL, and gzip variants
- per-file validation, progress, cancellation, errors, and run links; one invalid or failed file does not stop other files
- new selections append to the active queue; distinct selected files each get their own run, even when filenames match
- retries keep the original run UUID, check its current state, and use create-only artifact delivery so a competing accepted upload is never replaced
- accepted uploads remain distinct from completed ingest; `queued: false` is shown as waiting for worker recovery
- the page stays open to show the whole batch; local navigation and run links open a new tab while uploads are active
- file bytes remain browser-local until transferred; leaving the import page aborts the active request and discards remaining queued selections, so unfinished entries require re-selection after navigation or reload

## Inventory

Inventory is a dense, server-backed browsing workspace. Results remain in stable server order; the UI does not imply that a visible-page sort applies to the complete project.

Tabs:

- files and folders
- shares
- endpoints

Main UX patterns:

- a compact command bar with debounced search; press `/` outside an input to focus it
- progressive guided filters, run scope, and advanced query controls instead of a permanently expanded form
- active filter chips with individual removal and a clear-all action
- server-backed equals and exclude shortcuts on supported table values, plus copy-exact-value actions
- separate provider, resource-kind, file/directory, exposure, and deletion filters with SharePoint-safe terminology; `USER_VISIBLE` is always explained as assessed-identity visibility rather than public exposure
- a free-text DSL editor with examples, validation, and apply/clear actions
- column pickers, compact/comfortable density, sticky headers, and optional size, allocation, timestamp, and file-attribute columns
- known-page number navigation over the scalable cursor API, plus browser-native CSV downloads backed by bounded-memory server batching so large exports stream to disk instead of accumulating in browser or API memory
- visible copy actions for SMB/NFS connection paths and safe open/copy actions for canonical SharePoint HTTPS URLs; SMB file rows target their parent directory
- compact observed-access summaries with expandable per-capability evidence; write/control observations remain visible even when a drop-box-style share denies listing
- explicit loading, no-match, request-error, and partial-ingest states; failed requests do not relabel old rows as current results
- complete filter, tab, query, and eligible run context in the URL for refreshes and shareable links

Only `COMPLETE` and `INGESTING` runs can scope inventory. `INGESTING` results are labelled partial, and unavailable run states are explained rather than producing silent empty results.

Project collaboration happens here through shared investigations:

- save the current inventory state as a project investigation
- update an existing shared investigation
- apply a saved investigation back into the page state
- delete no-longer-useful saved investigations

Saved investigations are project-scoped and opened from the command bar. The dialog reports a bounded legacy result and disables new saves with clear recovery guidance when the project limit is reached; existing views can still be updated or deleted. Column and density preferences are browser-local.

## Run explorer

The run page is split into focused tabs instead of one long mixed screen:

- `Overview`
- `Diagnostics`
- `Diff`
- `Explore`
- `Search`

What each tab is for:

- `Overview` gives quick run context and baseline hints
- `Diagnostics` defaults to collection issues and offers connection observations or all diagnostics, with server-side category, severity, and search filters and links back into search
- `Diff` compares the run with a baseline run
- `Explore` walks endpoints -> shares -> items
- `Search` finds items inside the run without browsing the hierarchy

Run-scoped saved search presets are browser-local and separate from project-shared inventory investigations.

Run artifact provenance includes content type, size, and a copyable SHA-256 when supplied by the API. Provider-aware runs also show collection perspective, authentication type, assessed identity, discovery completeness, and snapshot semantics. The run explorer warns before comparing contexts that are not semantically equivalent and reports stable-ID path changes as moves/renames. It shows the same compact, expandable share-access and exposure evidence as project inventory. Item views format collected size and modification timestamps when present. Project inventory additionally exposes optional allocation size, creation, last-access, metadata-change, file-attribute, provider identity, canonical URL, and deletion columns.

Broad subnet scans can produce many service timeouts or refusals. These appear as neutral connection observations with their original diagnostic details retained, rather than inflating the primary collection-issue count. A connection observation does not prove the host is down; legacy SMB records may include authentication timeouts. An ingest with only connection observations is not described as clean collection, and partial coverage stays visible. Older API responses without classified counts retain the original issue-count behavior.

## Continuous monitoring

The monitoring workspace is split by operator intent:

- `Sources` shows registered collection identities, freshness against the configured interval, last success/failure, coverage, and whether automatic comparison and policy evaluation are enabled. Project admins can change only the display name, interval, and automation switch; collector credentials are never managed in the browser.
- `Findings` is a server-filtered, keyset-paginated analyst queue. Severity, status, policy, source, and text filters are URL-backed. Operators can inspect bounded evidence and occurrence/activity history, assign a project member through a searchable keyboard-accessible picker, record lifecycle decisions with optimistic revision checks, and apply atomic updates to the selected page.
- `Changes` lists durable comparisons without treating queued, running, retry-delayed, failed, or indeterminate work as complete. A comparison investigation separates resource changes from keyset-paginated item additions, removals, moves, metadata changes, permission-evidence changes, and explicitly indeterminate rows.

Source and comparison investigations keep materialized inventory/change evidence separate from derived policy-evaluation state. Queued/retrying/evaluating work polls at a bounded interval. When evaluation reaches terminal `degraded`, operators/admins can request an idempotent retry; exact `409`/`429` guidance remains visible and the page reloads authoritative state. Missing or partial comparison summaries are shown as unpublished instead of being interpreted as zero or causing a render failure.

Selection controls are hidden for viewers who cannot mutate findings. Bulk selection is deliberately limited to the currently loaded page, and the interface states that scope before an update. Structured revision conflicts preserve the server's actionable message so an analyst can reload instead of overwriting another decision.

Finding queue rows include only the evidence trust state. Selecting a finding performs the separately audited detail read before rendering its bounded summary, limitations, and references. Project-level activity timelines expose only workflow fields needed by viewers; request IP, user-agent, correlation data, and token identifiers remain restricted to the admin audit surface.

Sources also links to a full-width **Collection history** page with retained run dimensions, diagnostic counts, provenance context, and baseline/current selection. Changes uses bounded source search, preserves saved filters through navigation, and links to that history. Comparison details show side-by-side coverage and observed count deltas, resource and item field differences, per-resource item history, and evidence pivots into the exact retained run/resource. Missing snapshots remain unavailable evidence. Findings and completed comparisons offer server-generated JSON and printable HTML reports with visible omission metadata and download errors. See [coverage history and evidence reports](../coverage-history-and-evidence-reports.md).

## Permission interpretation

Resource evidence uses three separate planes:

- provider-reported permission entries and their collection coverage
- non-mutating capability observations for the collector's assessed identity
- conservative computed conclusions supported by those inputs

The UI does not turn missing group expansion, inheritance, identity, or collection evidence into a denial. Effective access, anonymous/external exposure, broad internal access, and the collector identity's observed ability are labelled independently. Large entry sets remain cursor-paginated, and raw snapshots are rendered as bounded structured evidence rather than inserted directly into the page.

## Settings

Settings is sysadmin-only and split into five sections.

### General

Shows live counts and posture data:

- registration state
- user counts
- token counts
- project count
- password policy
- login lockout settings
- token hygiene
- recent audit activity

### Users

The IAM workflow is two-step:

- the main `Access` page is a directory and creation surface
- the per-user detail page handles approvals, activation, sysadmin state, password resets, membership edits, and bulk all-project assignment

### Projects

Project administration supports search, project detail, membership review, rename, and guarded deletion. Deletion requires typing the project name and removes database state plus stored run artifacts.

### API Tokens

Global API token administration with:

- free-text search
- pagination
- create, update, rotate, and revoke flows
- one-time secret reveal on create or rotate

### Audit Log

Global audit search and bounded CSV/JSON export. When `X-Export-Truncated: true` is returned, the page keeps the completed download but shows a persistent warning with the planned row count and directs the administrator to narrow the active filters or use the archival pipeline.

## Shared UI patterns

Pending finding/source updates remain tied to their original project and record. Bulk finding actions require a confirmed current queue page; filter changes and failed reads clear the selection. Failed action-permission reads expose a dedicated retry and keep writes unavailable until permissions are confirmed. User administration serializes pending changes, and token issuance/rotation preserves an undiscarded one-time secret.

Dialogs and evidence sheets share focus containment, skip hidden/disabled controls, keep disclosure summaries reachable, restore their opener, and retain scroll locking while another modal remains open. Only the foremost modal handles Escape.

- `StatePanel` for loading, empty, and error states
- `StatusBanner` for inline workflow feedback
- `Dialog` for destructive or sensitive admin actions
- `SecretReveal` for one-time token display

API reads have finite request budgets that cover both headers and response bodies. A session-check outage is shown as retryable service failure rather than as a logout. Mutation timeouts and upload transport failures report an unknown outcome so operators inspect current state before retrying.

## Runtime configuration

The published Nginx image generates `/runtime-config.js` at container startup. The browser loads it before the Vite bundle, so the same image can use deployment-specific values without rebuilding:

- `VITE_API_BASE_URL` — relative API path, default `/api`
- `VITE_CSRF_COOKIE_NAME` — must match `AUTH_CSRF_COOKIE_NAME`
- `VITE_CSRF_HEADER_NAME` — must match `AUTH_CSRF_HEADER_NAME`

The startup hook accepts only a relative API path and conservative cookie/header characters. Invalid values stop the UI container before Nginx starts.

## Color preference and system changes

The Color theme control keeps an explicit accessible name at every visible breakpoint. System follows operating-system changes while the application is open, including the anonymous login page after navigation unmounts. Explicit Light/Dark choices remain authoritative over later OS changes. A shared application/control tracker owns one system subscription and releases it after all consumers unmount; OS changes do not write user settings. Optional blocked storage keeps the current preference in memory, and readable missing/invalid stored values default to System. This state contains no evidence or authorization data. [Reviewed source and native/browser scope](../engineering/evidence/2026-12-21-theme-accessibility.json).
