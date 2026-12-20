# Project policy settings

Project administrators can configure the seven existing built-in finding policies without supplying executable rules. Team/SLA workflows and local AI are deferred.

## Configuration and historical meaning

Each project starts at implicit configuration revision 0 with the existing defaults. Administrators may enable/disable policies, choose a severity, and adjust `smb.write_observed.minimum_allowed_capabilities` from 1 to 6. The other six policies describe binary evidence and accept no numeric thresholds. Unknown identifiers/fields, duplicate overrides and unsupported thresholds fail validation. A request contains at most seven overrides.

Saving requires the current `expected_revision`; simultaneous edits cannot silently replace each other. Every successful save creates immutable history and increments the project revision, even when returning to an older configuration. Rollback selects a previous revision (including defaults at 0) and **creates a new revision**. Notes are limited to 1,000 characters. Publication is audited and keeps current session/member guards through the commit. API tokens, viewers and operators cannot publish, roll back or preview.

Policy version, project configuration revision and catalogue version/hash have separate meanings. The existing policy versions remain 1. A finding's latest authoritative evidence records its applied configuration snapshot/revision/hash and effective policy; each new occurrence retains the configuration that produced that occurrence. Existing occurrences are not rewritten. Disabling a policy suppresses future evaluation; it does not resolve existing findings. Raising the SMB observation threshold likewise does not prove that earlier write access ended and cannot automatically resolve it.

Every new job freezes an immutable policy snapshot at its first validated worker claim, before artifact reads or materialization. A resume/retry reuses that snapshot even if an administrator changes settings while the job runs. Publishers and first claimants serialize on the same project configuration head. The worker validates the persisted run/comparison project; queue messages do not establish ownership. Invalid stored configuration hashes or unsupported catalogues fail closed.

Migration `0023_policy_configuration` records an explicit cutover timestamp. Runs/comparisons created before that cutover lazily receive catalogue-v1/default-revision-0 snapshots, preserving legacy interpretation without an unbounded historical backfill. Later subjects freeze the current revision at first claim. Snapshot and revision database triggers reject updates; deleting an attributed user may clear only the historical actor foreign key.

## Preview

A preview applies proposed overrides to one **complete retained run or comparison**. It examines at most 200 retained resource/change rows, projects at most 8 KiB per JSON cell before decoding, and returns at most five example IDs per policy. The response identifies the selected subject, base revision, proposed configuration hash, examined count, truncation and oversized rows.

Preview performs no collection and writes no findings. Its counts apply only to examined retained evidence. Missing, pruned, incomplete or incompatible evidence remains unknown; zero matches do not establish absence. `coverage.complete` is always false and the UI must retain that explanation. The endpoint rechecks current authorization after the potentially expensive read before returning evidence-derived counts. Normal database statement/lock deadlines still apply.

## API

Routes are under `/projects/{project_id}/policy-configuration`.

| Operation | Access / input |
|---|---|
| `GET` | Current project viewer; API tokens additionally need `read:findings` |
| `PUT` | Current project-admin session; `expected_revision`, bounded `policies`, optional `note` |
| `GET /history` | Viewer/read scope; newest-first revision cursor; limit 1–100, default 50 |
| `POST /rollback` | Current admin session; `expected_revision`, `target_revision`, optional `note` |
| `POST /preview` | Current admin session; bounded overrides plus `subject: {kind: run\|comparison, id}` and limit 1–200 |

Responses use schema version 1 and expose `revision`, `catalogue_version`, `catalogue_hash`, `configuration_hash`, effective policies and update time. An optimistic conflict is HTTP 409 with `POLICY_CONFIGURATION_STALE`; reload and review the current revision before submitting again. Invalid stored configuration is HTTP 503 with `POLICY_CONFIGURATION_INVALID`, requiring operator investigation rather than silently reverting to defaults. A missing/cross-project preview subject returns no other project's evidence.

Management JSON is bounded before decoding: 32 KiB, a 10-second receive deadline and 64 nesting levels. Oversize, receive timeout and excessive nesting return safe 413/408/400 errors; ordinary malformed JSON retains the framework's validation contract. Notifications use this same management-body guard. Authenticated JSON/errors prohibit HTTP storage.

## Browser workflow

Open **Policy settings** in the project navigation. Viewers and operators can inspect the current configuration and immutable history. A fresh project-admin session is required to preview or publish; cached roles never enable these actions. Findings show the configuration used for their latest evaluation and each historical occurrence, including the explicit legacy-default interpretation.

Edit the supported fields, optionally add a publication note, preview one complete retained snapshot, then review the project, expected revision and proposed changes before confirming. History offers a reviewed rollback; returning to revision 0 also requires confirmation. These operations create a new revision and do not rewrite existing findings. The preview always displays its incomplete coverage and bounded sample counts.

A conflict, unavailable configuration or uncertain network outcome requires a fresh read and review before another publication. Writes are never replayed automatically. If navigation interrupts a pending publication, a session-scoped notice links back to the affected project and the returning view refreshes configuration/history. A retained draft remains read-only until its partial changes are explicitly reviewed against the current revision; unrelated newer settings are preserved. Pending writes request the browser's native leave-page warning, subject to browser policy.

The outcome notice does not take focus from an unfinished notification signing-secret disclosure. Fresh private authorization denials withdraw the current view and pending evidence reads. Configuration, notes and preview evidence are not stored in the shared publication handoff or a persistent browser cache.

## Rollout and catalogue maintenance

Back up the database, stop/finish current workers according to the existing maintenance procedure, migrate through `0023`, and roll out **matching new API and worker versions together**. Old workers cannot honour project overrides. Do not expose editable project settings while any old worker can claim new work. Existing deployments are not modified by local validation.

`contracts/finding-policies-v1.json` is the authoritative metadata. API and worker carry verified JSON/pure evaluator copies because their Docker build contexts are isolated. Run `python scripts/check-policy-contract.py` to detect drift; `--write` deliberately regenerates those copies for review. The API's ordinary test suite runs the parity gate, so CI fails if a copy changes independently. The catalogue contains metadata and strict known dispatch identifiers, never runnable code. Published v1 metadata is immutable: a future catalogue version needs an explicit compatibility/migration implementation retaining support for existing snapshots; editing v1 in place would invalidate their recorded hashes.

To downgrade, first stop the new workers and return active project settings to reviewed defaults. Preserve required configuration/snapshot history before removing `0023`; its downgrade deletes that configuration history. Already-recorded finding occurrence evidence is not automatically rewritten. Rehearse on restored disposable data before the intended deployment and retain the cutover/rollback decisions with the release evidence.
