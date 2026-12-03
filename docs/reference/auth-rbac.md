# Auth and RBAC

This is the current access model used by the API and the UI.

## How authentication is resolved

Requests are checked in this order:

1. bearer access token
2. cookie session token
3. hashed API token

Cookie-authenticated unsafe methods also go through CSRF checks when CSRF protection is enabled.

Long artifact uploads revalidate the account, session or API token, current scopes, and project role before selecting the stored artifact. Inventory CSV exports revalidate at each database batch; global audit exports also recheck sysadmin rights. Revocation can therefore stop a download after headers or earlier rows have been delivered. Discard an incomplete download; the terminal export audit records failure. These boundary checks cannot retract previously delivered bytes.

An optional OIDC authorization-code flow can establish the same local cookie session. The callback validates one-time Redis-backed state, a browser-bound correlation cookie, PKCE, nonce, issuer, audience, authorized party, signature, signing-key intent, and token lifetime before resolving a local user. OIDC does not bypass the active-and-approved user gate.

## OpenID Connect login

OIDC is disabled by default and uses one statically configured provider per deployment. There is no runtime provider discovery or user-selectable issuer.

Secure defaults are deliberate:

- ID tokens must normally include `email_verified=true`.
- Automatic user provisioning is off.
- Automatic email linking is off; sysadmins can pre-bind the configured issuer's exact immutable subject from the user detail page.
- Enabling automatic provisioning or email linking requires an explicit email-domain allowlist.
- Existing issuer/subject bindings resolve before mutable email policy. Automatic matching accepts only the standard OIDC `email` claim covered by `email_verified`; arbitrary username claims are not treated as verified email.
- An ID token without `kid` is accepted only when exactly one compatible signing key exists; ambiguous key sets fail closed.
- Email-domain allowlist entries must be canonical DNS names; schemes, ports, paths, wildcards, and whitespace are rejected.
- Keep email verification enabled. If a trusted provider omits `email_verified`, leave both automatic paths disabled and pre-bind exact subjects; existing issuer/subject bindings do not depend on mutable email claims.
- Provisioned users are approved non-sysadmins and receive no project membership automatically.
- An issuer/subject pair is durably bound to one local user; a later email-claim change cannot move that binding.
- Binding reads, administrative bind/no-op operations, and unlink operations are audited without placing the raw provider subject in audit metadata. Unlink revokes the user's existing local sessions.
- The identity provider, not Share Sentinel, owns MFA, Conditional Access, password policy, and upstream account recovery.

Protect the OIDC client secret and the Redis/Postgres state used by the flow. Changing the configured issuer creates a different identity namespace; plan and test such a migration instead of editing it casually on a live deployment.

## User state gates

For user-based access, the account must be both:

- active
- approved

That means self-registered users can exist in the system before they are allowed to sign in.

## Registration and password policy

Self-registration is optional and controlled by configuration.

Password rules are also configuration-driven and are enforced in the same way across:

- self-registration
- admin-created users
- password changes
- seeded admin bootstrap

If the seeded admin password does not meet the configured policy, bootstrap fails with a clear error instead of continuing with a broken setup.

## Project roles

Project access is based on three roles:

- `viewer`
- `operator`
- `admin`

In practice:

- `viewer` can read dashboard, inventory, runs, source health, comparison history, findings, and stored permission/effective-access evidence
- `operator` adds run/upload/comparison actions plus finding assignment and lifecycle decisions
- `admin` adds source monitoring configuration, project membership, audit, and self-service project-token management

## Sysadmin role

Sysadmin is separate from project roles. It unlocks the global settings surface and user administration APIs.

Typical sysadmin-only actions:

- user lifecycle management
- approvals
- global token administration
- global audit access
- cross-project membership management
- project creation

## API token scopes

API tokens are project-scoped and scope-checked.

Important rules:

- token scopes must satisfy the endpoint's required scopes
- a `write:<resource>` scope also satisfies `read:<resource>` for the same resource; for example, collector tokens with `write:runs` can read the run status needed to reconcile an ambiguous upload
- token role cannot exceed the owner's project role
- non-sysadmin scope choices are constrained to the defaults allowed for that project role
- token creation, rotation, and revocation are all audited

Monitoring adds `read:findings`, `write:findings`, `read:sources`, and `write:sources`. Role-default tokens receive only the matching role level: viewers read both surfaces, operators also write findings, and admins also write source configuration. Existing explicit-scope tokens are not silently broadened during an upgrade.

## Safety rails

The API blocks several easy-to-make lockout mistakes.

### User admin safety

- you cannot disable your own account
- you cannot unapprove your own account
- you cannot remove your own sysadmin access
- the last active approved sysadmin cannot be removed or demoted

### Project admin safety

- the last project admin cannot be removed or demoted

### Token safety

- self-service token creation requires a real user login
- revoked tokens cannot be updated or rotated
- token role cannot exceed the owner's current membership role

### Session safety

- password changes revoke active refresh sessions
- disabling or unapproving a user revokes active refresh sessions

## Rate limiting and guardrails

There are a few extra protections around the auth surface:

- login throttling with lockout
- fail-closed, NAT-tolerant per-client ceilings on OIDC start/callback requests plus a low post-state browser-correlation ceiling
- a non-blocking per-replica token-exchange bulkhead and short IdP availability backoff, surfaced through bounded metrics and actionable login errors
- rate limits on login, refresh, registration, token creation, and artifact upload
- request IDs attached to responses for tracing

## Where the UI surfaces this

- the login page reads `/auth/registration-settings`
- the login page shows the configured OIDC action and maps callback failures to operator-friendly recovery guidance when SSO is enabled
- the settings overview reads `/auth/security-settings`
- the `Access` settings page reflects approval and role guardrails through dialogs and server error handling
- the `Tokens` settings page exposes role and scope rules through the global token workflow
