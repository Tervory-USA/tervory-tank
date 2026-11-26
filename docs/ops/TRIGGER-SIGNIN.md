# Trigger sign-in

The Tervory account pool serves staff and client administrators in every country at **auth.tervory.com**
on the existing Boston server. The sole Coolify resource is **trigger-signin**,
in `ops/trigger-signin/`, with its own PostgreSQL and named volumes. ZA runs no
sign-in server or setup job. Region selects where work runs, not identity.
Zenas ZA, ZA Tank, the Workspace, all product hosts, CLI, window and mobile
trust this same issuer. There is no fallback or Workspace device approval page.

## Founder deployment

1. Fill the setting names in sections A and B of
   [FOUNDER-SETTINGS.md](FOUNDER-SETTINGS.md) directly in Coolify. No secret values
   or rendered compose exports belong in Git. Only Boston Tank and setup receive
   the setup token. The read-only configuration token is shared by Boston
   Tank/Workspace/setup and ZA Tank; it cannot write links, grant roles, mint
   sessions or approve devices. Match the own-session key between the Workspace
   and ZA Tank for authenticated list/revoke only.
2. Have Claude review and merge the coordinated cutover. Deploy Tank's additive
   registry schema and consumers, then the single Boston resource from
   `ops/trigger-signin/docker-compose.yml`. Use its pinned image digests and the
   existing Coolify proxy network, HTTPS certificate and h2c API transport.
   Do not create another server, attach a Tank database or delete old volumes.
   The Boston database/bootstrap/login volumes retain their previous physical
   names so renaming the resource cannot silently create an empty database.
   Those storage names are not additional sign-in resources or issuers.
3. Run Boston's `tervory-setup`. The reused #589 pattern creates one Tervory
   project, public PKCE Workspace app, native CLI device app and project roles.
   It reads existing tenants through both Tanks' capability-protected
   `/v1/case-studies/clients` APIs, deduplicates UUIDs and creates one native
   organisation per existing tenant regardless of home region. It writes
   immutable links only to Boston's registry API, never directly to SQL.
   Re-run after adding tenants and on redeploy. Expired machine credentials
   fail closed and must be renewed in Coolify.
4. Project/client IDs and issuer are published automatically to Tank and the
   Workspace. Generated setting names are `TRIGGER_SIGNIN_ISSUER` and
   `TRIGGER_SIGNIN_CLIENT_ID`; nobody copies IDs, subjects or JSON mappings.
   ZA Tank reads the canonical registry through the authenticated, no-store
   Boston Workspace configuration endpoint; it never accepts a local issuer
   or an alternative if Boston is unavailable.
5. The first founder account is created from `TRIGGER_SIGNIN_ADMIN_EMAIL`.
   Its initial password is Coolify-generated and nobody uses it. Setup turns on
   email from the `TRIGGER_SIGNIN_SMTP_*` settings (the password is referenced
   from the existing Coolify mail secret by name, never viewed or typed) and
   sends the founder one setup email to set their own password and, if wanted,
   a passkey. Setup records the founder's native subject in the founder
   allowlist and grants the Tervory project's `org_admin` in the tenant
   organisations. Later admins are linked by native subject and tenant, never
   email. Self-registration grants no tenant access.
6. Deploy the Workspace and shared CLI release together. Setup configures native
   branding, the original logo/Inter and Trigger sign-in page/email names against
   the approved [frames](../figma/SIGN-IN-FRAMES.md), using supported APIs only.
   Preserve upstream email bodies, action
   URLs and substitutions. Remove obsolete Coolify names listed in the PR.
   Keep retired regional data volumes untouched: no automatic account matching,
   live-data migration or deletion is implied.
7. Enable the encrypted backup worker for Boston's single database and preserve
   its private bootstrap volume. Founder acceptance covers app.tervory.com,
   product hosts, window, and `tervory login --region us-east` plus
   `tervory login --region za`. Both approve at auth.tervory.com; only work
   endpoints differ. Check sign-out, own-session revoke, organisation A/B/A
   isolation and client refusal on founder pages. Record head, work region,
   surface and result, never secrets or device codes.

## Identity and operation

`user_id` is the verified native `sub`, unchanged across work regions. Email,
names and metadata are display data only. `tenant_admin` comes only from the
requesting Tervory project's signed `org_admin` grant. Other project roles,
unlinked organisations, unsigned human assertions and retired credentials are
refused. Private conversations and CLI sessions retain the verified issuer.

Setup reserves native organisation IDs durably before creation in its private
bootstrap volume. Retries recover by reserved ID, never name or email. Published
Tank bindings remain authoritative. Losing a pending reservation requires
operator reconciliation, not automatic identity matching.

The unchanged, digest-pinned upstream images inherited from #589 are configured,
never patched, forked or renamed inside their AGPL-3.0 source. Required upstream
image/API spellings remain unchanged. Trigger sign-in is separate from Trigger
CRM and its tool namespace and hostname.

Offline rows S01–S06 in `tests/acceptance/test_trigger_signin.py` cover sign in,
sign out, organisation switching, both CLI work regions and founder refusal.
Synthetic RSA keys/fake upstream HTTP and disposable PostgreSQL prove integration
boundaries, not live founder acceptance or historical screenshot validity.

## Customer sign-in on client sites

The customer issuer is `https://customer-auth.tervory.com`. Each client has a separate public OIDC application, native organisation, exact HTTPS origins and publishable widget key. Customer IDs in Tank use `customer:<verified sub>`. Organisation and audience come from the verified token. A customer token has no Workspace or CLI authority. Client backends can use the issuer's standard OIDC discovery document at `/.well-known/openid-configuration` and the JWKS it advertises. Verify the signing algorithm, signature, expiry, issuer, the site's own client audience and authorised party, and the site's native organisation. Use names and verified email only as contact details.

The customer deployment is a separate Compose project in `ops/trigger-signin/compose.customers.yml`. Every service requires the explicitly selected `customers` profile. The setup and backup images are built by the manually dispatched Trigger customer sign-in images workflow. Use their immutable digests in the customer image settings. Supply independent database, bootstrap, session, SMTP, and backup settings and a dedicated backup bucket. The shared edge network carries only the public API and login services. Route the issuer's hosted-login prefix to `customer-login:3000` and its OIDC and API paths to `customer-api:8080` using h2c. The proposed widget host is `customer-widget.tervory.com`. Route only `/v1/customer-widget/` there to Tank. Keep tenant requests on the client's home Tank when configuring ingress. Neither hostname nor routing is activated by this change.

`TRIGGER_CUSTOMER_ORGANISATIONS` maps existing tenant UUIDs to the client name, `origins_setting`, `colours` (primaryColor, backgroundColor and fontColor), and the supplied `logo` and `font` (file and MIME type). Place the supplied assets under the tenant UUID in the customer brand-assets store. The origins setting for each client contains two lists, `production` and `test`. Use complete HTTPS origins with no path or wildcard. Setup reserves native organisations and keeps publishable keys by tenant in `widget-keys.json` and writes the SHA-256-keyed public application directory to `widget-clients.json` in the customer bootstrap store. Supply this directory as `TRIGGER_CUSTOMER_WIDGET_CLIENTS` on the appropriate Tank. Enable the corresponding tenant binding and scoped contacts-write PAT in Trigger CRM and set `TRIGGER_CUSTOMER_CRM_ENABLED` on that Tank and its CRM connector. A conflicting contact email never links two identities.

Paste the matching publishable key into the script below. Include it on the site's root page, which receives redirect, popup and sign-out callbacks, and on each page where the control belongs. The script uses oidc-client-ts 3.5.0 (Apache-2.0, https://github.com/authts/oidc-client-ts) bundled with jwt-decode (MIT, https://github.com/auth0/jwt-decode). Both are served by the widget host.

```html
<script defer src="https://customer-widget.tervory.com/v1/customer-widget/assets/widget.js" data-widget-key="PUBLISHABLE_WIDGET_KEY"></script>
```

`TRIGGER_CUSTOMER_WIDGET_WORDING` contains a wording map for each tenant UUID. Supply only approved page 24 wording and its version. Required keys are `sign_in`, `sign_out`, `consent_heading`, `consent_body`, `consent_yes`, `consent_no`, `marketing_opt_in`, `withdraw_consent` and `consent_version`. Missing wording leaves the control empty and closes the consent endpoint. The customer can still use the authenticated withdrawal route.

Customer sessions and consent require the existing Tank tenant-role RLS rollout. The customer tables follow the rollout on `tank.command_threads`. Tank checks that row security is active for its current connection before recording a customer.

On sign-in the widget posts an empty object to `/v1/customer-widget/{key}/session` using the customer ID token as a bearer credential. The response indicates whether the customer already chose. An explicit choice posts `consent`, `consent_version` and optional `marketing` to `/consent` under the same key. Tank records the decision using its database clock. It records the network class of the direct peer and the user agent. Only a committed yes can create or update the CRM contact. Withdrawal posts an empty object to `/withdraw` and preserves the audit history. Case-study counts use first observed customers, distinct authenticated sign-ins and first successful contact sync, scoped to the client and reporting period.
