# Private account and Mux source candidates

Base: Zin.Zan `7c919824f13ce02cbe97f33888d827bb98bb910e`; companion Tank/Workspace base `55b7d6fe029af6a3f14715d1159c251f03c817dc`. These are isolated private worktrees, not changes to #65/#66, another active lane, deployed settings or services. Both integrations default off. Exact candidate commits and hashes are in the private handoff receipt.

## Account path

Workspace hosts the existing read-only Worker shell at `/private-viewer` and `/console/review-embed`, its scripts/assets, and the existing `/v1/zinzan/private-viewer/*` API through a narrow server proxy. It does not proxy owner authoring pages. Owner-issued account links select the configured Workspace origin; capability links retain their original Worker origin/behavior.

`workspace/app/zinzan/viewer-bridge.ts::viewerAttestation(method, target)` obtains `auth()` and `signinToken()` from the existing server-only SigninDirectory session and calls existing `commandRequest`. `POST /v1/access/zinzan/viewer-attestation` depends on Tank's existing `identity`, then independently verifies the existing Workspace OIDC token/audience and selected organisation with `identity_oidc.verify/principal`. Actor tenant/subject must equal that verified identity. It derives:

```
{principal:{issuer,subject,organisation_id,tenant,member:true,expires_at},assertion}
```

`expires_at` is verified credential expiry, not publication permission expiry or the assertion TTL. The existing Tank v1 HMAC signature binds product `rig`, member role, exact method, path plus query, and compact principal bytes; its existing nonce/60-second freshness applies. No role promotion, email join, login audience or new identity provider exists.

Workspace replaces any incoming `X-Zinzan-Account-Attestation`, forwarding only its own base64url signed envelope and the specific private-viewer cookie. OIDC/Workspace cookies/service keys stay off the Worker/browser. Same-origin POST, fetch-site restrictions, path bounds, fixed configured HTTPS origin, no redirects, no-store, response bounds and deadlines apply. The Worker native entry calls `account_bridge.bind` for a request-scoped environment, verifies through the existing `tank_account_adapter`, consumes the nonce once, and retains only that request's verified principal for repeated policy checks. Separate HTTP requests must present fresh signatures. Existing publication/assignment/session expiry, tenant and revocation checks still run before/after awaited work.

Configuration names only (all unset/off in this candidate): Workspace and Tank `ZINZAN_PRIVATE_ACCOUNT_BRIDGE=tank-signed-v1`; Workspace's configured `ZINZAN_CONSOLE_ORIGIN` identifies the Worker; Worker `PRIVATE_VIEWER_ACCOUNT_MODE=tank-signed-v1` and `PRIVATE_VIEWER_ACCOUNT_ORIGIN` identify the Workspace host for account links. The existing Tank `TANK_KEY_RIG`/Worker `TANK_KEY` trust is reused. No values were read or changed. Mobile credentials lacking this existing Workspace OIDC proof fail closed; no conversion of unverifiable user strings is supported.

## Private Mux path

`0018_private_mux.sql` adds a server-owned immutable binding:

```
{tenant,publication,video,revision,video_sha256,asset_id,playback_id,revoked}
```

An insert must match an active exact publication and the original tenant-owned upload's immutable media hash. Only monotonic revocation can update the row; deletion/replacement is prohibited. There is no browser binding-write endpoint, migration backfill, provider upload or automatic transcoder. Later provisioning must evidence that the immutable Mux asset/playback pair represents those exact approved source bytes; this candidate does not assert provider-side equivalence without that evidence.

Worker `private_mux.binding/describe/stream` selects a mapping only in `PRIVATE_MUX_MODE=signed-hls-v1`. No mapping preserves original private MP4. A selected but invalid/revoked binding fails closed; it cannot become public media. The timeline keeps its exact same-origin `/media` URL and adds only `private_media_format:"hls-v1"`.

Worker uses existing `tank_dispatch.dispatch`, deriving `/v1/agents/zinzan/private-playback` from the established grants route. The existing signed `zinzan-edge` service assertion and Postgres nonce verifier protect Tank's route. Exact body:

```
{tenant_id,publication_id,video_id,revision,video_sha256,asset_id,playback_id,expires_at}
```

The response is `{format:"zinzan-private-mux/1",reference:<exact echoed body>,manifest:<signed URL>}`. Only the server receives it. Tank uses the existing `moot_mux.mint_playback_jwt` implementation (RS256, `aud:v`, playback-ID subject), with an explicit Zin.Zan key map: `ZINZAN_MUX_SIGNING_KEY_ID` and `ZINZAN_MUX_SIGNING_PRIVATE_KEY`. **There is no read/fallback to Moot credentials.** `ZINZAN_PRIVATE_MUX=signed-hls-v1` is required; unset disables signing. No deployed/service key was created, accessed or configured; unit keys exist only in memory.

Root manifest, nested manifests, segments, maps and keys stay behind the original publication route. Child handles use the existing AES-GCM seal with tenant and exact binding hash as authenticated context; provider URLs/tokens remain encrypted. Handles are not access authority: every request still passes the same account/capability or owner session and publication checks. The proxy rejects redirects, foreign origins, malformed/unsupported HLS tags, variable substitution, steering, expired handles and incorrect lease echoes; it buffers bounded objects (256 KiB manifest, 8 MiB binary) and rechecks mapping/publication before release. Requests have a five-second bound and private/no-store responses. Lease/child lifetime is at most 60 seconds and publication expiry can shorten it. Previously delivered bytes cannot be clawed back.

The player uses VOD media time, not the live programme clock. Hls.js requests are restricted to the exact private media path. Native HLS uses that same path. CSP permits the internal MediaSource blob needed by hls.js; arbitrary blob inputs remain rejected. Fatal media errors clear the source and make a bounded fresh timeline/root attempt; another immediate failure stops. Resume time/play intent is applied only to the new load generation. No unsigned or provider-URL fallback exists.

The parser deliberately accepts only `https://stream.mux.com` child URLs and a bounded conventional HLS VOD tag set. No live manifest was fetched to justify additional CDN domains, tags, redirects, DRM or low-latency extensions. Real Mux layouts outside that supported subset fail closed and remain an explicit provider-acceptance gap.

## Evidence and limits

`tests/edge/source_bridge_contract_test.py` exercises only new source contracts. It uses generated in-memory RSA/JWKS with the real existing OIDC verifier, real Tank assertion signing/verification and real Mux JWT signing. Nonce storage and binding lookup are small unit doubles; pure storage functions are extracted without JS imports. No HTTP Worker adapter, SQL suite, mock browser, production credentials, native startup or provider request runs. Checks cover issuer/audience/expiry/organisation/tenant denial, signature tampering/target mismatch/replay, per-request expiry, exact media binding and withdrawal, HLS child parsing/unsafe origin/extension denial, and native callsite registration. Python AST, widget syntax and Workspace TypeScript transpilation check the new files. Transpilation is not a full Next.js type/build check.

A focused parser check found an unsupported steering tag bypass through the URI branch; this was fixed with an explicit tag allowlist. Review separated actual credential expiry from assertion freshness. No previously denied host was retried. Historical native green #66 is not evidence for these candidates.

## Native acceptance checklist — deferred, no owner-run request

1. Use exact Zin.Zan and companion Tank/Workspace candidate commits; ensure native Pyodide and pinned dependencies are already available through a permitted runner. Never retry the denied route or replace native evidence with these unit checks.
2. Run the canonical native Worker check plus the new account/private-HLS acceptance under normal supported tooling. Complete actual Next.js type/build validation and verify all exact proxy routes, static assets and CSP with generated ordinary studio media.
3. With local authorized OIDC/JWKS and disposable databases, traverse Workspace sign-in → Tank attestation → account grant → assigned library → immutable private playback. Test subject/issuer/org/tenant mismatch, missing/expired token, forged headers, assertion replay, revoked assignment and publication deadline before/after delayed reads. Verify the viewer's credential expiry remains distinct from publication expiry and a member cannot author/publish.
4. Apply migration 0018 to a disposable seeded pre-candidate D1 database. Prove exact-asset/revision checks, immutable mapping/history, monotonic revoke, cross-tenant denial, old MP4/capability compatibility and rollback of rejected inserts. No native D1 migration assertion has run for this new migration.
5. Use a separately authorized disposable signer/provider boundary with no live credentials to verify root/variant/key/segment byte flows, Range behavior, object limits, tampered/cross-publication encrypted handles, expiry during I/O and revocation during retrieval. Confirm provider URLs, tokens, storage paths and session credentials never reach browser responses/logs.
6. In native desktop/touch and actual supported browser engines, prove 2D timing, >60-second playback/paused lease renewal, seek/resume, retry rate limit, no stale buffered continuation after denial, iframe close/reopen and native-HLS fallback. These new player paths have syntax/contract evidence only, no browser claim.
7. Only under later explicit authorization, verify an actual signed Mux asset/source receipt and its real manifest/CDN grammar. Do not broaden the host allowlist or enable a mapping merely to make an unsupported layout play. Remote D1/R2, live IdP/Mux and physical devices remain unverified; deployment/credentials/PR changes are not part of this handoff.

Focused source-contract replay (review tooling, not owner execution): `TANK_SOURCE_DIR=<companion Tank checkout> python tests/edge/source_bridge_contract_test.py` from the Zin.Zan checkout. This command runs no native Worker and makes no network requests.
