# Local security validation contracts

The December 20 programme uses synthetic identities and data, disposable PostgreSQL schemas, a dedicated Redis instance, private artifact directories and test-owned loopback services. It does not scan deployments or contact an external identity provider. Team/SLA features and local AI are outside this programme.

## Authorization and publication boundaries

The native matrix covers anonymous, inactive, unapproved, expired/revoked/stale sessions, project outsiders, viewer/operator/admin sessions, scoped API tokens and a system administrator without project membership. Positive controls must perform their permitted operation. Denials must leave domain state unchanged and return no foreign counts, metadata or evidence. System administration does not imply project evidence access; API tokens cannot acquire session-only IAM powers.

| Contract | Executable coverage |
|---|---|
| Project, members, sources, findings, history, runs, inventory and comparisons | `test_authorization_matrix_postgres.py`, `test_security_evidence_matrix_postgres.py` |
| Global IAM, individual user changes, external bindings and bulk memberships | `test_security_global_admin_matrix_postgres.py`, `test_security_iam*_postgres.py`, `test_security_membership_revocation_postgres.py`, `test_security_settings_revocation_postgres.py` |
| Token metadata/project boundaries and personal account mutations | `test_security_token_boundaries_postgres.py`, `test_security_personal_mutation_postgres.py` |
| Publication after a real target/FK lock wait, credentials/role/scope revoked before release | `test_security_ordered_revocation_postgres.py`, `test_security_evidence_mutation_revocation_postgres.py` and the IAM/settings cases above |
| Refresh consumption, last-admin safety and source/policy/notification lock ordering | `test_security_concurrency_postgres.py`, `test_security_feature_lock_order_postgres.py` |
| Inventory and audit export next-batch revocation, lease release and terminal audit | `test_security_export_revocation_postgres.py` |
| Lost upload acknowledgement, create-only retries, real worker processing and duplicate Redis delivery | `test_security_upload_delivery_postgres.py` |
| Query/cursor/body/path/output bounds and safe errors | `test_security_input_output_postgres.py`, `test_safe_error_logging.py`, `test_safe_boundary_logging.py`, `test_request_boundary_server.py` |
| Local OIDC callback/session, state/CSRF/origin, redirects, bounded network failure and established-library claim/rotation behavior | `test_security_oidc_network_postgres.py` |

Mutation admission uses current credentials, project role and token scope after potentially blocking target work. Changes staged before that decision remain rollbackable. Actor serialization and existing project/system-admin guards prevent lock inversions; identity/member row locks hold accepted authority through audit and commit. Ordinary short reads do not promise to retract bytes already delivered.

A project token can inspect/revoke only its owner's tokens in that same project. An authenticated session retains its existing all-own-token workflow. Last-admin protections, optimistic revisions and immutable upload preconditions remain separate requirements.

## Error and stream handling

HTTP diagnostics retain a static event, request ID, exception class, validated SQLSTATE and bounded file/function/line frames. They omit raw exception messages, SQL/bind values, source lines, local variables and request URLs. Project cleanup partial-failure replies retain the authorized artifact reference with a static recovery message.

The request middleware owns the complete ASGI HTTP lifetime. This prevents a second raw Uvicorn traceback after application redaction, including streaming and background failures. If a stream has already started, its failure closes an incomplete response; no final success chunk is fabricated. Cancellation still unwinds operation cleanup and preserves cancellation control flow with argument-free outer diagnostics. Startup/lifespan failures and fatal process-control errors are outside this HTTP contract.

## Reproduction and limits

Use the locked native Python 3.15 development environments. The API tests that start the worker require its locked dependencies/interpreter; later identity round trips additionally require the collector development dependencies. Keep runtime application dependencies separate from this cross-component test environment.

Set `SECURITY_TEST_DATABASE_URL` and `EVIDENCE_HISTORY_TEST_DATABASE_URL` to an explicitly disposable PostgreSQL database, `SECURITY_TEST_REDIS_URL` to dedicated loopback Redis and `SECURITY_TEST_WORKER_PYTHON` to an absolute locked worker interpreter. Run from `api`:

```sh
python -m pytest -q -p no:cacheprovider \
  tests/test_authorization_matrix_postgres.py \
  tests/test_security_*.py \
  tests/test_safe_error_logging.py \
  tests/test_safe_boundary_logging.py \
  tests/test_request_boundary_server.py
```

Missing native environment variables cause explicit skips; skips are not passes. Each case owns a UUID schema/identity/key namespace and bounded request/SQL/network budgets. No Redis database flush or shared-service termination is required. The local IdP uses ordinary established-library signing/validation and test-owned keys; it is a functional protocol contract, not cryptographic research.

Upload acknowledgement loss is injected at ASGI `response.start` after durable publication, not at a TCP proxy. The worker proof includes actual immutable files, PostgreSQL, Redis pending-entry claim and duplicate stream delivery. Boundary tests lower configured size limits to exercise production guards; they do not establish maximum-size throughput. Native Windows/WAM, live vendor interoperability, production topology and all-stack vulnerability clearance remain separate gates. See the [implementation ledger](engineering/implementation-2026-12-20.md) and [dependency-failure scope](dependency-failure-testing.md).

## Worker heartbeat file publication

Independent static review reproduced a native-host filesystem issue in the previous predictable `<heartbeat>.tmp` writer: a planted symlink could redirect the write and then become the published heartbeat. The writer now creates an exclusive unpredictable0600temporary file beside the destination, closes it before atomic replacement and removes it after serialization/publication failures. Replacing a final leaf symlink changes that directory entry rather than its target. The configured parent directory must remain operator controlled; native multi-user hosts should use a per-instance private parent rather than relying on a shared temporary directory. Container tmpfs isolation alone was not treated as proof for native hosts.

[Exact source and evidence](engineering/evidence/2026-12-21-heartbeat-publication.json): three previously failing filesystem cases plus one positive control, final461worker tests/no skips including six actual native recovery cases, and separate four-case native final-source replay. Existing heartbeat schema, intervals, daemon/main-thread separation and durable processing checkpoints are preserved. The final recovery rehearsal uses the rebuilt worker candidate; earlier image identities are retained as superseded evidence.

## Source analysis and secret scanning

The separate [static/secret tool environment](../scripts/security/README.md) runs pinned Bandit1.9.4 and checksum-verified Gitleaks8.30.1 on immutable raw Git blobs. Both CI and release validation require the gate before image jobs. Raw source/matches/diagnostics stay private; only bounded rule/version/path/line/source-hash metadata and counts are retained seven days. The source loader validates every path/size before blob reads, rejects tracked literal `.env` paths and links, and does not apply Git archive attributes.

Initial independent review proved that `git archive` could hide a tracked Python file through `export-ignore`; raw `ls-tree`/`cat-file` materialization now preserves that source and ignores `export-subst` transformation. Actual temporary Git repository regressions cover both attributes. The same review's heartbeat finding was fixed separately, rather than excused by the scanner disposition. Exact file-hash/version/line/expiry decisions cover reviewed MEDIUM/HIGH and secret matches; edits or expired decisions fail the gate. LOW counts remain visible. Review the actual matched source/callers before changing the registry.

[Evidence and exact tool/license inventory](engineering/evidence/2026-12-21-source-security.json) records native negative/privacy tests, actual CLI scans and rejected intermediate attempts. Static findings and synthetic-secret matches are dispositioned with bounded reasons, not removed through broad suppressions. The gate excludes ignored/untracked files and Git history, and establishes no runtime exploitability, deployment scan or all-stack clearance. Existing native authorization, dependency/image and provider/platform gates remain separate.
