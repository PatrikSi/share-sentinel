# Identity and membership snapshots

Collection, storage and the read API have passed their scoped independent native gates. The identity UI and final coordinated image/platform validation remain separate integration work; see the [completion ledger](engineering/implementation-2026-12-20.md).

Identity snapshots are run-owned evidence about provider identities and positive membership observations. They do not grant application access, replace project membership, resolve people by email/name, or establish a current Windows/SharePoint authorization decision. A name is a display label. Matching requires the exact provider, issuer, native ID and applicable run/server scope.

Snapshots retain their original collection interval, `as_of`, expiry, source method/version, coverage and consumer digest. Importing an old file does not refresh its source clock. “Fresh” means within the declared expiry policy; it does not prove that the provider's membership has remained unchanged. The artifact uploader's authenticated project access and content hash establish upload ownership/integrity, not the truth of a claimed directory origin.

## Opt-in Graph collection

SharePoint inventory can additionally collect memberships for explicitly selected Entra group UUIDs:

```bash
python collector/share_sentinel_sharepoint.py --auth token --token-env GRAPH_ACCESS_TOKEN \
  --identity-group 11111111-1111-4111-8111-111111111111 \
  --identity-max-groups 500 --identity-max-depth 8 \
  --identity-max-http-attempts 500 --output sharepoint-with-identities.ndjson
```

The usual approved SharePoint site/file permissions still apply to inventory. They do not authorize directory membership. Current Microsoft Graph documentation lists `GroupMember.ReadBasic.All` as least privilege for direct membership, including limited ID/type-only object information. Existing `GroupMember.Read.All` grants are accepted. Interactive/IWA/WAM scope requests add Basic only when `--identity-group` is explicitly supplied; app credentials use already granted `.default` roles. The collector does not change application registrations or grant consent. Verify actual permission availability in the intended cloud/tenant before use. [Microsoft direct-membership documentation](https://learn.microsoft.com/en-us/graph/api/group-list-members?view=graph-rest-1.0), [permission reference](https://learn.microsoft.com/en-us/graph/permissions-reference#groupmemberreadbasicall).

`--identity-hidden-membership` requires an already granted `Member.Read.Hidden` claim. It never adds that scope or requests hidden-membership consent. Without a confirmed grant the requested hidden assessment is `not_assessed`. Without the flag, hidden completeness is not asserted; the provider may still return data already authorized by the token. Hidden and caller-dependent visibility remain explicit limitations. Graph v1.0's documented service-principal omission makes semantic membership coverage partial even when every requested page succeeds. Empty/denied/partial responses never prove nonmembership. [Microsoft's documented v1.0 limitation](https://learn.microsoft.com/en-us/graph/known-issues?view=graph-rest-1.0).

The collector uses GET-only ID/type requests, follows each selected group's direct-member pages, and traverses nested groups breadth first. It does not enumerate every tenant group or use a flat transitive list as a fabricated nesting topology. Credentials stay on the selected Graph cloud origin, and continuation paths remain bound to the current group's members endpoint. Retries consume both the existing run-wide attempt budget and the identity sub-budget. [Direct versus transitive membership](https://learn.microsoft.com/en-us/graph/api/group-list-transitivemembers?view=graph-rest-1.0).

Defaults and hard ceilings are 100 roots, 500 expanded groups, 5000 nodes, 10000 edges, depth8, 100 pages/group and 500 HTTP attempts. The optional time budget is 600 seconds by default, configurable up to3600; an in-flight call also retains the existing connect/read timeout. Group/node/edge/depth/page/time/attempt limits, cycles, denied/failed pages and unknown object types remain visible coverage limitations. Partial identity collection preserves successful SharePoint inventory and its independent delta-publication rules.

## Windows SID evidence

Windows account SIDs are native identifiers, but `S-1-5-21-…` syntax alone cannot distinguish an AD domain from a machine's local SAM. Directory imports must explicitly assert their domain/server scope. Domain issuer IDs must match the account SID prefix; foreign-domain nodes require an explicit matching issuer. Built-in/local identities require machine/server scope. Equal local or built-in SIDs on unrelated machines do not establish the same principal. [Microsoft SID model](https://learn.microsoft.com/en-us/windows/win32/secauthz/security-identifiers).

On native Windows, export the current **process** token into a new private local file:

```powershell
py -3.14 collector\share_sentinel_identity.py --output C:\PrivateAssessment\process-token.json
```

The output directory must already exist and be controlled by the operator on a local filesystem with persistent ACL support (such as NTFS). The exporter rejects UNC/network drives, alternate streams, filesystems without persistent ACLs, symlinked parents and existing output files. It creates a protected owner/SYSTEM DACL at file creation, before writing evidence. Keep the directory private as well. The Linux container's `identity --help` explains this mode, but Linux cannot collect a native Windows token. [CreateFile security attributes](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-createfilew), [persistent ACL filesystem flag](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-getvolumeinformationw).

Before writing, the exporter also resolves the actual newly opened handle to a local volume GUID and checks its drive type and persistent ACL support. This binds validation to the file that would receive evidence when a parent junction changes after the initial directory check. Rejected handles and descriptor-conversion failures mark only that newly created empty file for deletion by handle, then close it. `WINDOWS_IDENTITY_EXPORT_CLEANUP_INCOMPLETE` means deletion or closure could not be confirmed: inspect the selected directory and retry in a private local directory. It does not expose a path or native error detail or delete a newly resolved path. The directory must remain operator controlled throughout publication. [Final handle path and network-share limitation](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-getfinalpathnamebyhandlew), [volume information by handle](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-getvolumeinformationbyhandlew), [handle-based deletion](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-setfileinformationbyhandle).

Only `TOKEN_QUERY` is used. User/group SIDs and projected enabled/deny-only attributes come from bounded native token buffers, with at most4096 group records. `TokenHasRestrictions` is recorded as **has been filtered**; privileges, restricted-SID evaluation and full access-token semantics are not reconstructed. A deny-only SID cannot strengthen allow evidence. [GetTokenInformation](https://learn.microsoft.com/en-us/windows/win32/api/securitybaseapi/nf-securitybaseapi-gettokeninformation), [SID attributes](https://learn.microsoft.com/en-us/windows/win32/secauthz/sid-attributes-in-an-access-token), [TokenHasRestrictions meaning](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ne-winnt-token_information_class).

This is flat local process-token evidence, not an AD nested-group export and not the remote SMB server's token. Local process credentials can differ from SMB NTLM/Kerberos credentials. Registry machine GUIDs remain machine-scoped provenance and are not SMB negotiation server GUIDs. No membership path from this snapshot becomes a remote SMB access assertion. Native Windows token/ACL behavior requires the native Windows test gate; Linux parser/mocked-token tests do not establish that platform pass.

Attach an existing SID export explicitly to a normal authorized network collection:

```bash
python collector/share_sentinel_collector.py --hosts approved-hosts.txt --share-types smb \
  --username 'DOMAIN\assessment-user' --smb-permissions root \
  --identity-snapshot-import process-token.json --output network-with-identities.ndjson
```

Choose authentication using the existing [collector instructions](../collector/README.md); passwords/tokens belong in the supported protected environment inputs. This documentation does not authorize a live target scan. Up to4 import files are accepted, each a bounded regular file of at most16MiB; symlinks, duplicate JSON keys, inconsistent identifiers/counts, missing nodes, conflicting token attributes and unknown fields are rejected before scanning. Original source clocks, snapshot IDs and the source export digest/run ID are retained while transport records bind to the destination run. Compact `.json` output is rejected for identity evidence; use NDJSON, optionally gzip.

### Directory export adapter

There is no bundled remote AD/LDAP/SAM discovery or membership write capability. An approved read-only directory exporter may use `collector/identity_snapshot.py` to construct the strict import contract. This synthetic POSIX example demonstrates direct edges and explicit issuer scope; it is not evidence that a real directory was queried:

```python
from datetime import UTC, datetime, timedelta
from pathlib import Path
import uuid
from identity_snapshot import SnapshotBuilder, write_bundle

observed = datetime(2026, 12, 20, 12, tzinfo=UTC)  # Original source observation.
group = "S-1-5-21-1-2-3-512"
user = "S-1-5-21-1-2-3-1001"
builder = SnapshotBuilder(
    run_id=str(uuid.uuid4()), provider="windows_sid",
    issuer={"namespace": "windows_domain_sid", "id": "S-1-5-21-1-2-3"},
    roots=[{"native_id": group}], scope_kind="windows_directory_import",
    now=observed, expiry_hours=24,
    provenance={"method": "windows_directory_import_v1", "collector": "synthetic-adapter",
                "collector_version": "1", "consistency": "imported_snapshot"},
)
group_key = builder.add_node({"native_id": group}, "group")
user_key = builder.add_node({"native_id": user}, "user")
builder.add_edge(group_key, user_key)
bundle = builder.finish(retrieval_state="partial", semantic_completeness="unknown",
                        limitations=["synthetic_example_not_directory_validation"],
                        now=observed + timedelta(seconds=1))
Path("private-export").mkdir(mode=0o700)  # New operator-owned directory.
write_bundle("private-export/directory.json", bundle)
```

If the source reports a remote Windows server scope, `windows_server_guid` uses UUID syntax whose no-hyphens string is the raw16-byte SMB negotiation GUID in wire order, matching collected `server_guid` metadata. Do not silently substitute a Windows display GUID byte-order conversion, host name or registry machine GUID. The API requires a strong, matching endpoint identity for server-local bindings; name-fallback endpoints remain unknown.

## Artifact, storage and recovery contract

Identity evidence declares schema2 and artifact feature `identity_membership_v1`. Its ordered records are `identity_snapshot`, `identity_node`, `membership_edge`, `identity_snapshot_end`, inside the existing single `run_meta`/`run_end` framing. Header and source end records are mandatory. Nodes precede referenced edges. Each record is capped at64KiB, provenance at16KiB, and normalized header at60000 bytes; unknown fields, sensitive key names and ambiguous time/count/type values are rejected. Collection intervals cannot exceed24hours, expiry cannot exceed7days after `as_of`, and questionable future timestamps beyond5minutes remain consumer limitations.

Provenance permits bounded IDs, versions and source descriptions, with nesting depth at most3, at most32 object fields/list entries and at most1024 characters per string. Sensitive key names and URL-shaped string values, including URLs embedded after other text or inside nested values, are rejected with static errors. This also excludes ordinary URLs: current producers need native IDs and method/version assertions rather than URL provenance. These checks do not prove that arbitrary text contains no credentials. Uploaders remain responsible for keeping secrets out of imported evidence and display labels; the consumer does not establish a provider origin from those assertions.

Migration `0026_identity_snapshots` adds snapshots, nodes and scoped membership edges. Composite node references prevent cross-snapshot edges. The worker owns canonical keys and digests, preserves exact duplicate replay, rejects conflicting values, and shares database transactions with physical-line progress. Missing ends, unbound/invalid records, count/root mismatches, unsupported types, cycles or analysis depth limits cannot publish a complete graph. Declared retrieval/completeness and consumed coverage stay distinct. Run reset/delete cascades this evidence; there is no mutable global identity cache or separate identity-retention policy.

`scripts/validate-ndjson.py` accepts schema1 inventory and schema2 declared permission/identity records, retaining exact inventory count checks. Its normal mode validates bounded identity record fields against their snapshot header. `--summary-only` needs only the standard library and checks framing, declared features, byte bounds and inventory counts. Neither mode replaces the worker's persisted reference, count, temporal-quality or graph-completeness assessment.

## Read API

All routes below are project/run scoped and require current project viewer access plus both `read:runs` and `read:inventory`. Read authorization is inherited from the shared current-session/token checks. Snapshot data is published only for terminal runs; cursors bind the project/run/snapshot/digest and filters. Detailed reads are audited and use the standard no-store/error-redaction behavior.

Each response checks current authorization again after analysis and any run-row wait, holding the publication guard through its read audit commit. Artifact/source-epoch or consumer snapshot changes produce `IDENTITY_EVIDENCE_CHANGED`; reload the evidence explicitly. Cursors expire after15minutes and also bind the operation/filter/consumer state. They never convey access. No background polling or replay is required by these reads.

- `GET /projects/{project}/runs/{run}/identity-snapshots`: at most50 summaries with issuer, interval, expiry/freshness, declared/consumed coverage, counts, digest, limitations and provenance.
- `GET .../identity-snapshots/{snapshot}/nodes` and `/edges`: at most200 rows/page with scoped cursors. Kind/member/parent filters use exact stable keys.
- `GET .../identity-snapshots/{snapshot}/membership-paths?subject_key=…&group_key=…`: bounded positive paths, at most10 paths, depth8,1000 visited edges and1000 analysis states. A zero-edge identity-equality path is not a membership observation.
- `GET .../resources/{resource}/identity-explanation?snapshot_id=…&subject_key=…`: bounded matches between observed subject/group paths and existing direct permission principals/entries, including exact join basis and limitations. No path upgrades an allow/deny conclusion.

An absent path under partial/stale/questionable/capped evidence is unknown. A complete reported source can say only `not_observed`, not current `not_member` or a current denial. Existing provider-computed decisions retain their separate strict prerequisites; group paths do not satisfy them. Unknown inheritance, separate SMB share ACLs, token privileges, conditional permissions and caller-trimmed Graph data remain unresolved authorization inputs.

Resource explanations share one bounded graph/analysis budget across at most100 ACL principals and200 matching direct entries. Responses are capped at1MiB; rights or entry projections that exceed their own bounds remain explicitly omitted/truncated. Analysis has a5second admission budget plus the database's configured statement/lock limits. A503 `IDENTITY_ANALYSIS_DEADLINE` is retryable after narrowing the selection; a413 `IDENTITY_RESPONSE_LIMIT` requires bounded detail pages. `IDENTITY_EVIDENCE_INVALID` requires operator inspection of stored diagnostics rather than automatic write-back. Unsupported contracts and unreconciled details retain explicit unavailable states.

Issuer binding uses exact Entra tenant/cloud context or explicit Windows directory issuer/native SIDs. A server-local Windows binding requires matching strong raw-wire server GUID metadata; local process-token evidence cannot bind remote SMB principals. Legacy identifiers are admitted only through the documented exact mapping, never a display name/email/host alias. All explanations retain `effective_decision: unknown` and historical-observation limitations. [Read API validation](engineering/evidence/2026-12-20-identity-api.json) records the reviewed source and actual test scope.

Controlled tests cover contract bounds, explicit issuer separation, Graph mock transports/paging/retry/scope limits, native-memory SID parsing, PostgreSQL replay/FKs/migration, and current-worker full/resumed ingestion. Live Graph, AD, SMB identities, consent changes and native Windows behavior were not exercised on the Linux development host; record those platform gates separately from mock/native-Python passes.

## Inspecting identity evidence in the UI

Open a resource's **Access evidence** panel from Inventory or a run's resource browser, then choose **Load identity evidence**. Loading the controls makes a fresh audited snapshot read. Choose a stored snapshot and subject by their stable IDs; names are secondary display labels. Source/issuer, collection interval, expiry, consumer digest, declared/consumed quality and limitations stay visible. Unsupported or unfinalized snapshots show provenance without pretending to return an empty successful node list.

**Explain selected subject** matches retained direct permission records and historical membership paths for that resource. **Load stored groups** and **Inspect selected group's paths** inspect one exact stored group; **Load stored direct edges** is a separate paged view. All positive paths remain historical observations, and effective authorization remains unknown. Partial, stale, failed, disabled or deny-only token evidence cannot strengthen allow evidence; missing paths cannot prove current nonmembership or denied access. Local Windows process-token evidence cannot establish remote SMB membership.

Every explicit read uses current server authorization and normal audit admission. Expired/changed continuations withdraw their loaded pages and offer **Reload identity snapshots**; they are not retried automatically. A fresh access denial withdraws the whole shared evidence panel, including sibling provider/analysis details, until explicit revalidation. Project/run/resource, sign-in or security-generation changes hide prior details immediately. Collapsing and reopening identity details starts fresh reads; no identity body or authority is persisted in browser storage. The local expiry timer changes presentation only and does not poll the API or establish server freshness.

[Exact source and validation scope](engineering/evidence/2026-12-21-identity-ui.json) distinguish synthetic browser workflow/accessibility evidence from actual backend recovery and live provider/native Windows acceptance.
