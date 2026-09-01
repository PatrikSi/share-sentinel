# Security review

Review date: 2026-09-01
Target: Share Sentinel `dev` continuous-monitoring expansion
Scope: API, worker, collector, UI, dependency manifests, containers, and reference Compose topology

## Outcome

No known high- or critical-severity dependency advisories remain in the reviewed manifests. The core authentication, project authorization, upload, ingest, and administration paths have automated coverage. The repository is suitable for an initial open source publication with the deployment limitations below stated explicitly.

This is a code and configuration review, not a penetration test or certification.

## Findings

### SS-SEC-001 — Vulnerable dependency set

- Severity: High
- Status: Resolved
- Affected: `api/requirements.txt`, `worker/requirements.txt`, `collector/requirements.txt`, `ui/package.json`
- Resolution: upgraded the affected Python dependency chains and moved the UI to React Router 7.18.2, PostCSS 8.5.26, and NanoID 3.3.18. Current `pip-audit` checks for all Python development manifests and `npm audit --audit-level=high` report no known vulnerabilities.
- Regression control: `.github/workflows/ci.yml` and `.github/dependabot.yml`

### SS-SEC-002 — Unrestricted host and CORS configuration

- Severity: Medium
- Status: Resolved
- Affected: `api/app/config.py:109`, `api/app/config.py:162`, `api/app/main.py:29`
- Resolution: added trusted-host middleware, explicit CORS methods and headers, production rejection of wildcard CORS, validation of proxy CIDRs, and fail-fast production hostname requirements.
- Verification: configuration and request tests in `api/tests/test_config.py` and `api/tests/test_request_context.py`

### SS-SEC-003 — Mutable or contaminated container inputs

- Severity: Medium
- Status: Mitigated
- Affected: `api/Dockerfile:1`, `worker/Dockerfile:1`, `ui/Dockerfile:1`, and service `.dockerignore` files
- Resolution: version-pinned base images, service `.dockerignore` files so host dependencies cannot overwrite locked build output, no API compiler toolchain, and unprivileged API, worker, and collector processes.
- Remaining risk: version and application tags are registry-mutable by design. Published application images carry source/revision labels, provenance, and SBOM attestations, but deployments requiring immutable inputs must enforce resolved registry digests separately.
- Verification: clean container builds, high/critical Trivy scans, image-user inspection, Nginx config test, and non-root artifact write check

### SS-SEC-004 — JWT validation contract

- Severity: Medium
- Status: Resolved
- Affected: `api/app/security.py:59`, `api/app/deps.py:64`
- Resolution: replaced the vulnerable JWT dependency, pins `HS256`, verifies issuer, requires `exp`, `iat`, `iss`, and `sub`, and rejects non-access token types.
- Existing controls: server-side user/session-version checks invalidate cookies after logout-all, password changes, disable, and unapproval.

### SS-SEC-005 — Browser response hardening

- Severity: Low
- Status: Resolved
- Affected: `api/app/middleware.py:45`, `ui/nginx.conf:11`
- Resolution: API request IDs now accompany nosniff, frame, referrer, and permissions headers; auth and cookie responses are non-cacheable. The UI ships a restrictive CSP and equivalent browser headers.

### SS-SEC-006 — Secrets passed in collector arguments

- Severity: Medium
- Status: Mitigated
- Affected: `collector/share_sentinel_collector.py:44`, `collector/share_sentinel_collector.py:378`
- Resolution: collector CLI accepts SMB passwords, hashes, and API tokens through dedicated environment variables and redacts secret CLI values from artifact metadata.
- Remaining risk: environment variables are still sensitive process state. Protect the collector host, prefer Kerberos session credentials where available, and unset secrets after use.

### SS-SEC-007 — Docker socket trust boundary

- Severity: Medium
- Status: Resolved
- Affected: `docker-compose.yml`, `deploy/traefik/routes.yml`
- Risk: the gateway can read host container metadata through the Docker socket; compromise of a socket-aware component can increase impact.
- Resolution: the gateway now uses a static file-provider route to fixed Compose DNS upstreams and has no host socket mount. Its root filesystem is read-only, all capabilities are dropped, and privilege escalation is disabled.

### SS-SEC-008 — Sensitive raw artifact storage

- Severity: Medium
- Status: Deployment responsibility
- Affected: `docker-compose.yml:68`, `docker-compose.yml:130`, `docker-compose.yml:164`
- Risk: raw paths, hostnames, share names, and scan findings remain on filesystem storage; application-layer encryption and malware scanning are not provided.
- Control: keep storage private, use encrypted disks/backups where required, restrict volume access, and apply retention procedures outside the application.

### SS-SEC-009 — Cross-stack gateway discovery

- Severity: Medium
- Status: Resolved
- Affected: `docker-compose.yml`, `deploy/traefik/routes.yml`
- Risk: multiple Share Sentinel Compose projects on the same Docker host exposed identical Traefik router names and could be discovered by one another's gateways.
- Resolution: static upstreams resolve inside each Compose project's isolated `edge` network. Separate `control` and `data` networks prevent the gateway and UI from directly reaching Redis or Postgres.
- Verification: simultaneous development and production-style stacks routed only to their own API and UI services.

### SS-SEC-010 — Destructive confirmation enforced only by the client

- Severity: Low
- Status: Resolved
- Affected: `api/app/routers/settings.py:378`, `ui/src/pages/settings-project-detail-page.tsx:175`
- Risk: a sysadmin calling the API directly could delete a project without the exact-name confirmation presented by the UI.
- Resolution: the DELETE route requires a JSON body containing `confirm_name` and rejects anything other than the project's exact current name before deleting database rows or artifacts.
- Regression control: API router tests plus the live ingest-and-cleanup smoke test.

### SS-SEC-011 — Invalid bootstrap identity accepted until login

- Severity: Low
- Status: Resolved
- Affected: `api/app/config.py:71`
- Risk: bootstrap could create a seed administrator whose address failed the stricter login schema, leaving a fresh deployment without a usable administrator.
- Resolution: seed administrator addresses use the same validated email type during configuration loading, so startup fails before creating an unusable identity.
- Regression control: production configuration tests.

### SS-SEC-012 — Monitoring audit metadata growth and secret exposure

- Severity: Medium
- Status: Resolved
- Affected: audit event service, finding/source mutations, worker automation, and artifact reconciliation
- Resolution: recursive sensitive-key redaction now covers credentials, connection strings, assertions, keys, tokens, and token hashes; metadata depth, field count, collection length, text length, and serialized size are bounded before persistence. Atomic bulk finding changes retain a shared batch identifier and an event for every affected finding.
- Resolution: immutable non-FK project, user, and API-token references plus event-time labels preserve supported forensic attribution for new events when mutable parents are renamed or deleted. Concurrent lookup indexes precede restart-safe bounded legacy backfill and parent-deletion triggers; legacy live-parent rows receive upgrade-time labels, while prior orphans remain unrecoverable. Token secrets and hashes are never snapshotted.
- Remaining responsibility: the application does not choose an audit-retention period and Postgres is not an append-only/WORM sink. Audit backup, export, privacy review, external immutable forwarding, access review, and deletion policy remain deployment controls. Attribution orphaned before the snapshot schema existed cannot be reconstructed.

### SS-SEC-013 — SharePoint certificate and national-cloud boundary

- Severity: Medium
- Status: Resolved
- Affected: SharePoint collector authentication and Graph client configuration
- Resolution: supported cloud profiles bind authority, Graph audience/host, and SharePoint hostname suffix together; state is partitioned by cloud. Certificate files must be bounded regular files and, on Unix, owner-readable only, with symlink traversal rejected. Secrets, certificate material, imported tokens, and delta links are excluded from artifacts and logs.
- Remaining responsibility: protect collector state and process environment, use least-privileged application consent, and treat additional directory/group permissions as a separate reviewed opt-in.

### SS-SEC-014 — Effective-access overstatement

- Severity: High
- Status: Resolved within the current evidence boundary
- Affected: collector completeness, normalized permission evidence, comparison findings, and effective-access UI/API
- Resolution: direct provider grants, assessed-identity capability probes, and provider-computed decisions are separate evidence planes. Group membership, inheritance, partial retrieval, unresolved identity, NFS authentication, DFS targets, and incompatible snapshots remain explicitly unknown or indeterminate. Finding resolution requires authoritative coverage.
- Remaining risk: Share Sentinel is not a directory-service authorization simulator. A collector identity's observed access and an ACL entry do not by themselves prove every user's effective access.

### SS-SEC-015 — Multipart body parsed before application authorization

- Severity: High for an internet-exposed deployment
- Status: Mitigated in the reference Compose ingress
- Affected: `docker-compose.yml`, `deploy/traefik/routes.yml`, `api/app/routers/runs.py`
- Risk: the HTTP framework parses and may spool multipart files before endpoint authorization and application streaming limits run, allowing oversized unauthenticated requests to consume temporary storage.
- Resolution: Traefik's buffering middleware rejects bodies above a positive configurable ceiling with `413` before forwarding them. Only the exact artifact-upload route receives the `UPLOAD_MAX_BYTES`-sized allowance; ordinary API routes default to 2 MiB and static UI routes to 64 KiB. Separate gateway-local in-flight pools bound artifact, ordinary API, and UI buffering, with each pool running before its buffer and the artifact pool defaulting to two slots. Routers accept only the configured `APP_HOST`, preventing Traefik's default request-host grouping from multiplying those pools through alternate Host headers. A finite four-hour request-read deadline replaces Traefik's incompatible 60-second default for supported large uploads. The gateway has a dedicated spool volume, and CI proves host isolation, route-specific body ceilings, the artifact allowance, and in-flight admission.
- Remaining risk: an unauthenticated artifact body at or below the large ceiling can occupy one of the bounded slots. Keep the gateway loopback-bound behind an authenticated/rate-limited TLS ingress, reserve roughly `upload slots × artifact limit` plus headroom per gateway replica, and mirror both controls at the outer edge.

### SS-SEC-016 — External identity trust and account binding

- Severity: High
- Status: Resolved within the configured-provider boundary
- Affected: `api/app/services/oidc.py`, `api/app/routers/auth.py`, `api/app/models.py`, and OIDC deployment settings
- Resolution: OIDC is opt-in and fail-fast configured. The authorization-code flow uses PKCE, nonce, one-time Redis state, and an HttpOnly browser-correlation cookie. ID tokens require an allowed asymmetric algorithm, an exact issuer/audience, lifetime claims, a unique matching signing key (including a fail-closed exactly-one compatible fallback when `kid` is absent), matching key use/operations/algorithm, and authorized-party validation for multi-audience tokens. Provider redirects are disabled for token and key retrieval, responses and timeouts are bounded, and JWKS refresh uses a bounded single-flight path without holding its coordination lock during network I/O. NAT-tolerant admission limits, a post-state correlation limit, a non-blocking token-exchange bulkhead, and a short provider-failure backoff protect unrelated API work during login bursts or IdP outages. External identities are durably bound by hashed issuer/subject keys and resolve before mutable email policy. Automatic provisioning and automatic email linking are disabled by default; enabling either requires an explicit domain allowlist, and only the standard verified `email` claim can drive automatic linking. Audited sysadmin pre-bind/unlink operations provide a recovery path without enabling email matching, with an exact expected-issuer precondition guarding provider rollover.
- Remaining responsibility: protect the client secret and state stores, use HTTPS, configure only a trusted provider, keep verified-email enforcement enabled unless the provider's signed email semantics have been independently reviewed, restrict auto-provisioning to explicit domains, and test issuer/key rotation. The provider owns MFA and Conditional Access; Share Sentinel does not implement SCIM, discovery, or provider-driven session revocation.

### SS-SEC-017 — Authorization values exposed by server access logs

- Severity: High when OIDC is enabled
- Status: Resolved in the reference API image
- Affected: `api/Dockerfile` and OIDC callback handling
- Risk: Uvicorn's default access log includes the request query string, so retained container logs would capture short-lived OIDC authorization codes and state values.
- Resolution: the API image disables Uvicorn's query-bearing access log. Application request and audit logging remains path-only and deliberately excludes query strings, callback responses set `Referrer-Policy: no-referrer`, and the deployment hardening check prevents the unsafe server default from returning unnoticed.
- Remaining responsibility: configure every outer proxy, load balancer, APM agent, and log collector to redact or omit query strings on the OIDC callback route.

## Accepted product limitations

- No application-native MFA, SCIM, OIDC discovery, upstream logout/session revocation, or multi-provider selection. One statically configured OIDC provider is supported; it owns MFA and Conditional Access.
- No turnkey TLS or HA topology; TLS termination and proxy policy are deployment responsibilities.
- No malware/content scanner for uploaded artifacts.
- No formal compatibility guarantee for multiple application versions running during migration.
- No automatic notification connector, custom policy authoring, or retention scheduler.
- No complete group-membership/inheritance expansion or cross-provider effective-entitlement engine.
- No dedicated worker HTTP metrics endpoint or comprehensive per-stage tracing dashboard; the privileged API metrics endpoint exposes bounded durable backlog/age and dependency signals to a sysadmin session or the dedicated scrape token.

These limitations do not block an initial source release, but they should be revisited before high-assurance or large multi-tenant use.
