# Founder settings

Use this checklist when configuring a deployment. Start with the products going live, then the features you intend to enable. Keep each credential in its owning service or repository secret store. The regional and account instructions below explain where shared credentials go.

The optional section includes host, CI and test inputs for reference. Leave those in their owning runner or tool. Treat database and broker connection strings as secrets because they can include credentials. A star in a name stands for a room, source or connector chosen by the deployment. Enter only the concrete name for that integration.

Run `python scripts/settings_inventory.py` from the checkout for every discovered read, including its service, file, line and behavior at that location. It uses PyYAML and the TypeScript dependency from `npm ci --prefix workspace`. The checklist also keeps existing deployment settings that a provider, workflow or image consumes.

[To go live](#to-go-live) · [To switch on an engine feature](#to-switch-on-an-engine-feature) · [Optional](#optional) · [Regional setup and accounts](#regional-setup-and-accounts)

## To go live

Configure room-specific entries only for the rooms you launch. Configure the sign-in authority on servers a and b and the documented consumer credentials in each region. For model-backed service, choose the providers for the active routes in the feature section.

### Zin.Zan edge

| Name | Secret | When unset |
| --- | --- | --- |
| `ZINZAN_TNGO_SERVICE_TOKEN` | Yes | Tank refuses bind and unbind callbacks from the TNGO Brand Studio server. |
| `ZINZAN_SEAL_KEY` | Yes | Per-environment Worker connection encryption and job transfer authentication are unavailable. |
| `ZINZAN_TNGO_API_URL` | No | TNGO ownership checks require the official API origin for TNGO TV (https://tngo.tv). |
| `ZINZAN_TANK_ANALYSIS_URL` | No | Tracking cannot reach /v1/agents/zinzan/analysis. |
| `ZINZAN_TANK_PACKAGE_URL` | No | Package delivery cannot reach /v1/agents/zinzan/packages. |
| `ZINZAN_LIVE_WORKER_ORIGIN` | No | The approved workflow cannot locate the installed Worker. |
| `ZINZAN_LIVE_EMBED_URL` | No | The first production acceptance run requires the actual TNGO TV page on https://tngo.tv containing the embed. |
| `ZINZAN_LIVE_VIDEO_ID` | No | The TNGO TV acceptance run requires the published video ID with approved tracked moments. |
| `ZINZAN_LIVE_CHECKOUT_ORIGIN` | No | The acceptance run requires the client’s checkout origin. It ends at that origin before payment. |
| `ZINZAN_TRACKING_GRANT` | Yes | Supplied per reservation by the Worker from the Tank grant. The job cannot start without it. |
| `VIDEO_SHOP_MODEL_ROOT` | No | The tracking image supplies the verified weights directory. Tracking cannot start without it. |
| `ZINZAN_RESTORE_ADMIN_KEY` | Yes | The explicitly authorized tenant restore cannot authenticate. |
| `ZINZAN_TANK_GRANTS_URL` | No | The Worker cannot refresh the signed tenant grant snapshot from /v1/agents/zinzan/grants. |
| `ZINZAN_TRACKING_JOB_CAP_MICROS` | No | Tracking is disabled until a positive per-job maximum in micro-USD is configured. |
| `ZINZAN_TRACKING_DAY_CAP_MICROS` | No | Tracking is disabled until a positive account-wide UTC daily maximum in micro-USD is configured. |
| `ZINZAN_LIVE_GPU_FLAVOR` | No | Live GPU tracking is off: Tank answers the live routes exactly as for an unknown path. Set it to a Hugging Face Jobs GPU flavour name such as t4-small or l4x1. |
| `ZINZAN_LIVE_GPU_HARD_CAP_MICROS` | No | Live GPU tracking cannot quote or start. It is the account-wide UTC daily maximum in micro-USD across every store's live shows, with no default value. |
| `ZINZAN_CONSOLE_ORIGIN` | No | The Zin.Zan console link uses https://zinzan.tervory.com. Set it only to point the link at another Zin.Zan edge, such as staging. The link is signed with `TANK_KEY_RIG`, which must equal the edge's `TANK_KEY`. |
| `ZINZAN_PRIVATE_ACCOUNT_BRIDGE` | No | Default off. Enables `/v1/access/zinzan/viewer-attestation` to mint short-lived signed viewer assertions for the Zin.Zan Worker. |
| `ZINZAN_PRIVATE_MUX` | No | Default off. Enables `/v1/agents/zinzan/private-playback` to sign short-lived private Mux HLS playback leases for the authenticated Zin.Zan Worker. |
| `ZINZAN_MUX_SIGNING_KEY_ID` | No | Mux signing key ID used when `ZINZAN_PRIVATE_MUX` is enabled. |
| `ZINZAN_MUX_SIGNING_PRIVATE_KEY` | Yes | Base64-encoded Mux signing private key used when `ZINZAN_PRIVATE_MUX` is enabled. |

### Autumbra

| Name | Secret | When unset |
| --- | --- | --- |
| `AGENT_DB_PASSWORD_GHOST` | Yes | The role provisioner cannot provision this room’s database password. |
| `TANK_KEY_GHOST` | Yes | Configure for this product when launched. Tank cannot authenticate the room with this key. |
| `AUTUMBRA_LIVE_TENANT` | No | GitHub variable. The tenant that owns tervory.com in Autumbra (its Cloudflare edge and Enforce room). Until set, the product-live-checks workflow's Autumbra job fails and says so. |
| `AUTUMBRA_LIVE_DOMAIN` | No | GitHub variable. The domain whose Cloudflare edge must be connected, for example tervory.com. |

### Base

| Name | Secret | When unset |
| --- | --- | --- |
| `AGENT_DB_PASSWORD_BASE` | Yes | The role provisioner cannot provision this room’s database password. |
| `TANK_KEY_BASE` | Yes | Configure for this product when launched. Tank cannot authenticate the room with this key. |
| `BASE_LIVE_TENANT` | No | GitHub variable. The AmmoSync tenant that holds the FFL list. Until set, the product-live-checks workflow's Base job fails and says so. |
| `BASE_LIVE_LIST` | No | GitHub variable. The name of the FFL list (Base batch) under that tenant; the check runs five of its records again once a day. |
| `BASE_LIVE_ENGINE` | No | GitHub variable, optional. The engine for that run, for example ffl; empty uses Base's default. |

### LiteLLM and model providers

| Name | Secret | When unset |
| --- | --- | --- |
| `LITELLM_MASTER_KEY` | Yes | Tank and LiteLLM lack their shared gateway credential. |

### Market Lab

| Name | Secret | When unset |
| --- | --- | --- |
| `AGENT_DB_PASSWORD_MARKET_LAB` | Yes | The role provisioner cannot provision this room’s database password. |
| `TANK_KEY_MARKET_LAB` | Yes | Configure for this product when launched. Tank cannot authenticate the room with this key. |
| `MARKET_LAB_LIVE_TENANT` | No | GitHub variable. The tenant of one of your own companies whose real feeds the Market Lab live check refreshes. Until set, the tiger-market-lab-live workflow's Market Lab job fails and says so. |
| `MARKET_LAB_LIVE_FEEDS` | No | GitHub variable, optional. Comma-separated source ids (for example sec_edgar,uspto) that must be On after the refresh; empty means at least one feed with stored rows. |

### Opli

| Name | Secret | When unset |
| --- | --- | --- |
| `TANK_KEY_OPLI` | Yes | Configure for this product when launched. Tank cannot authenticate the room with this key. |

### Radix

| Name | Secret | When unset |
| --- | --- | --- |
| `AGENT_DB_PASSWORD_RADIX` | Yes | The role provisioner cannot provision this room’s database password. |
| `TANK_KEY_RADIX` | Yes | Configure for this product when launched. Tank cannot authenticate the room with this key. |
| `RADIX_LIVE_TENANT` | No | GitHub variable. The tenant that has proven tervory.com in Radix. Until set, the product-live-checks workflow's Radix job fails and says so. |
| `RADIX_LIVE_DOMAIN` | No | GitHub variable. The domain Radix scans passively, for example tervory.com. Its DNS proof record must be published. |

### Rig

| Name | Secret | When unset |
| --- | --- | --- |
| `AGENT_DB_PASSWORD_RIG` | Yes | The role provisioner cannot provision this room’s database password. |
| `TANK_KEY_RIG` | Yes | Configure for this product when launched. Tank cannot authenticate the room with this key. |

### Shared stores and room databases

Postgres, Redis and Qdrant run on servers a and b themselves (founder, 8 Dec 2026), for the main stack and for ZA. There is no database account to open anywhere: make up the passwords below, and the backups go to R2 with the keys under Storage and backups. The servers' own Postgres takes over on the other server by itself if one goes down.

| Name | Secret | When unset |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | Yes | The shared database cannot initialize or authenticate dependent services. |
| `QDRANT_API_KEY` | Yes | Qdrant and its clients lack their shared access credential. |
| `SEARXNG_SECRET` | Yes | Search lacks its deployment signing secret. |

### Skala

| Name | Secret | When unset |
| --- | --- | --- |
| `TANK_KEY_SKALA` | Yes | Configure for this product when launched. Tank cannot authenticate the room with this key. |

### Storage and backups

| Name | Secret | When unset |
| --- | --- | --- |
| `R2_ACCESS_KEY_ID_UPLOADS` | Yes | Tank uploads, the main stack backup job and the servers' own database backups (pgBackRest, every minute and nightly) lack their scoped R2 access identity. |
| `R2_ACCESS_KEY_ID_ZENAS` | Yes | The regional backup deployment and ZA's own database backups require their scoped storage configuration. With ZA on, the release stops and names it. |
| `R2_ACCOUNT_ID` | No | The regional backup deployment requires its scoped storage configuration. |
| `R2_BACKUP_RECIPIENT` | No | The backup job refuses to create an unencrypted backup. |
| `R2_BUCKET_ZENAS_ZA` | No | ZA Zenas storage refuses to use the unconfigured regional bucket. |
| `R2_SECRET_ACCESS_KEY_UPLOADS` | Yes | Tank uploads and the main stack backup job cannot authenticate to R2. |
| `R2_SECRET_ACCESS_KEY_ZENAS` | Yes | The regional backup deployment requires its scoped storage configuration. |

### Tank

| Name | Secret | When unset |
| --- | --- | --- |
| `TANK_REQUIRE_ASSERTION` | No | Defaults off. Enable after Workspace and the room images support signed requests. |
| `TANK_WORKSPACE_ASSERTION_KEY` | Yes | Workspace and Tank share this organisation setting for Workspace assertions. Required when enforcement is on. |
| `TANK_ROOM_ASSERTION_KEY` | Yes | Tank alone uses this organisation setting to sign per-task room notes. Required when enforcement is on. |
| `ROOMS_DOOR` | No | Set to `servers` by the server layout, never by hand. Unset, Rig store rooms are off. |
| `DEVELOPER_DOOR_ENABLED` | No | `true` opens Tank for developers: tenant admins make developer keys with a monthly budget each, and developers call Tank with them and read their receipts. Off by default; switch on in the test phase. |
| `TRIGGER_SHOPIFY_ENABLED` | No | `true` opens the Trigger News app's door: a tenant admin links a Shopify shop (its key is shown once and pasted into the app), and each article the shop publishes becomes a Trigger post on the networks chosen, as drafts for approval or scheduled automatically. Off by default; switch on in the test phase. |
| `VOUCH_ENABLED` | No | `true` opens Vouch: tenant admins give each agent a monthly budget, an auto-approve line and a vendor list; agents ask before buying, a person decides held purchases, and each purchase gets one receipt. The client's own accounts pay; Tervory never holds money. Off by default; switch on in the test phase. |
| `TANK_API_KEY` | Yes | Workspace requests cannot authenticate to Tank. |
| `LIVE_CHECK_FOUNDER_USER` | No | GitHub variable. Your own sign-in user id (one of the founders Tank lists). The Radix, Tisan, Trigger and Autumbra live checks use the founder corridors with it; until set, the product-live-checks workflow's jobs for those four fail and say so. |
| `TANK_REGION` | No | Confirm the region of each deployment. Compose supplies regional defaults in the shared stacks. |
| `TANK_API_DOCS_ENABLED` | No | Set true to serve Tank’s API documentation and OpenAPI schema. |
| `TANK_VAULT_KEY_VERSIONS` | Yes | JSON object mapping decimal versions starting at 2 to encoded keys. Tank writes with the highest version. Retain older entries and the original version 1 key for reads. |
| `TANK_VAULT_KEY` | Yes | Tank cannot seal or open stored credentials. |

### Tiger

| Name | Secret | When unset |
| --- | --- | --- |
| `AGENT_DB_PASSWORD_TIGER` | Yes | The role provisioner cannot provision this room’s database password. |
| `TANK_KEY_TIGER` | Yes | Configure for this product when launched. Tank cannot authenticate the room with this key. |
| `TIGER_LIVE_TENANT` | No | GitHub variable. Custom Nation's tenant, which watches the live-check page. Until set, the tiger-market-lab-live workflow's Tiger job fails and says so. |
| `TIGER_LIVE_URL` | No | GitHub variable. A real public product page on Custom Nation that Tiger must read (name, price, currency, stock). |

### Tisan

| Name | Secret | When unset |
| --- | --- | --- |
| `AGENT_DB_PASSWORD_TISAN` | Yes | The role provisioner cannot provision this room’s database password. |
| `TANK_KEY_TISAN` | Yes | Configure for this product when launched. Tank cannot authenticate the room with this key. |
| `TISAN_ENQUIRY_DIR` | No | Generated sites refuse contact-form enquiries until it names a private, persistent folder outside the site. |
| `TISAN_LIVE_TENANT` | No | GitHub variable. The tenant of one of your own sites built by Tisan. Until set, the product-live-checks workflow's Tisan job fails and says so. |
| `TISAN_LIVE_SITE` | No | GitHub variable. That site's slug. Its reviewed build must answer on its preview address and hand over intact. |

### Trigger

| Name | Secret | When unset |
| --- | --- | --- |
| `AGENT_DB_PASSWORD_TRIGGER` | Yes | The role provisioner cannot provision this room’s database password. |
| `TANK_KEY_TRIGGER` | Yes | Configure for this product when launched. Tank cannot authenticate the room with this key. |
| `TRIGGER_LIVE_TENANT` | No | GitHub variable. Your tenant with the Facebook page and Google profile connected in Trigger. Until set, the product-live-checks workflow's Trigger job fails and says so. |
| `TRIGGER_LIVE_WIDGET_KEY` | No | GitHub variable. The public chat widget key (tb1.…) of one store; it is public, it sits in the store's page. |
| `TRIGGER_LIVE_WIDGET_ORIGIN` | No | GitHub variable. That store's https origin, which the widget key allows. |

### Trigger sign-in

| Name | Secret | When unset |
| --- | --- | --- |
| `TRIGGER_SIGNIN_ADMIN_EMAIL` | No | The sign-in deployment fails Compose validation. |
| `TRIGGER_SIGNIN_ADMIN_TEMP_PASSWORD` | Yes | The sign-in deployment fails Compose validation. |
| `TRIGGER_SIGNIN_BOOTSTRAP_KEY_EXPIRATION` | No | The sign-in deployment fails Compose validation. |
| `TRIGGER_SIGNIN_CONFIG_TOKEN` | Yes | Tank and Workspace cannot retrieve the sign-in configuration. |
| `TRIGGER_SIGNIN_DB_PASSWORD` | Yes | The sign-in deployment fails Compose validation. |
| `CLIENT_SIGNON_REGISTRATION_ENABLED` | No | Private registration is disabled. Enable only after native invite and URL privacy checks pass. |
| `CLIENT_SIGNON_PROVISION_TOKEN` | Yes | Private registration and team invitations cannot send native invitations. |
| `CLIENT_SIGNON_RATE_KEY` | Yes | Registration refuses requests without the keyed rate-limit digest. Keep stable for registration retries. |
| `CLIENT_SIGNON_ADDRESS_LIMIT` | No | Registration requires a positive attempt limit for each email and each client address. |
| `CLIENT_SIGNON_NETWORK_LIMIT` | No | Registration requires a positive attempt limit per IPv4 /24 or IPv6 /64. |
| `CLIENT_SIGNON_WINDOW_SECONDS` | No | Registration requires a positive rolling window in seconds. |
| `CLIENT_SIGNON_INGRESS_KEY` | Yes | The Workspace Worker uses this binding on direct registration submissions with a Cloudflare client address. Configure the same private value at the registration handler. Other ingress deployments must replace both headers at the trusted boundary. |
| `CLIENT_SIGNON_APPROVED_WORDING` | No | New sign-on screens stay hidden until an approved wording map is supplied. |
| `CLIENT_SIGNON_TERMS_URL` | No | Product selection requires the HTTPS location of the published terms. Compose and the Workspace Worker default to https://tervory.com/terms (14 Dec 2026). |
| `CLIENT_SIGNON_LIVE_ENABLED` | No | The standalone signed-in live check is off. It always stays off in CI. |
| `CLIENT_SIGNON_TEST_ORGANISATION` | No | The live check requires the exact native test organisation name. |
| `CLIENT_SIGNON_TEST_STORE` | No | The live check requires the exact store site or store hash returned by Rig. |
| `CLIENT_SIGNON_TEST_SESSION_FILE` | Yes | The live check requires a file path to a signed-in Playwright storage state for the test admin. |
| `CLIENT_SIGNON_TERMS_VERSION` | No | Self-serve grants remain unavailable until the published terms version is configured. Compose defaults to 2026-12-14 (founder switched products on, 14 Dec 2026). |
| `TRIGGER_SIGNIN_DIRECTORY_TOKEN` | Yes | Workspace cannot authenticate directory lookups. |
| `TRIGGER_SIGNIN_LOGIN_CLIENT_PAT_EXPIRATION` | No | The sign-in deployment fails Compose validation. |
| `TRIGGER_SIGNIN_MACHINE_TOKEN` | Yes | First bootstrap can use its machine key. Completed setup requires the machine credential on subsequent runs. |
| `TRIGGER_SIGNIN_DATABASE` | No | In SERVER_SETTINGS. The sign-in database's name on the servers' own Postgres; uses zitadel. The day-one move (restore-to-servers) creates it. |
| `TRIGGER_SIGNIN_DB_USER` | No | In SERVER_SETTINGS. The sign-in database's owner on the servers' own Postgres; uses zitadel. |
| `TRIGGER_SIGNIN_LOGIN_TOKEN` | Yes | Existing login client token for the restored identity instance, supplied in SERVER_SETTINGS. |
| `TRIGGER_SIGNIN_MASTERKEY` | Yes | The sign-in deployment fails Compose validation. |
| `TRIGGER_SIGNIN_POSTGRES_ADMIN_PASSWORD` | Yes | The sign-in deployment fails Compose validation. |
| `TRIGGER_SIGNIN_PROXY_NETWORK` | No | The sign-in deployment fails Compose validation. |
| `TRIGGER_SIGNIN_SESSIONS_KEY` | Yes | Regional session listing and revocation cannot authenticate. |
| `TRIGGER_SIGNIN_SESSION_COOKIE_SECRET` | Yes | The sign-in deployment fails Compose validation. |
| `TRIGGER_SIGNIN_SETUP_TOKEN` | Yes | The sign-in deployment fails Compose validation. |
| `TRIGGER_SIGNIN_SMTP_PASSWORD` | Yes | The sign-in deployment fails Compose validation. |
| `TRIGGER_SIGNIN_WORKSPACE_SECRET` | Yes | The sign-in deployment fails Compose validation. |

### Servers (Hetzner, server-release)

| Name | Secret | When unset |
| --- | --- | --- |
| `CLOUDFLARED_VERSION` | No | Optional server-release variable that overrides the cloudflared release pinned in `ops/servers/cloudflared-version` for one release. |
| `CLOUDFLARE_ACCOUNT_ID` | No | One value for every workflow: the repository secret the Workspace deploy and the restore already read (server-release, engine-rollout and monitoring read the variable of the same name first, then that secret). The Cloudflare step and the release stop and name it; the restore workflow's Hyperdrive job stops before calling Cloudflare. |
| `CLOUDFLARE_API_TOKEN` | Yes | server-release and restore secret (one token: Tunnel, Load Balancing, DNS and Notifications edit, plus what the restore workflow's Hyperdrive job needs). The Cloudflare step and the release stop and name it; the Hyperdrive job stops before calling Cloudflare. |
| `CLOUDFLARE_ZONE_ID` | No | server-release variable. The Cloudflare step stops and names it. |
| `RELEASE_SIGNING_KEY` | Yes | server-release secret (ssh ed25519 private key). The release stops before publishing. |
| `SERVER_SETTINGS` | Yes | server-release secret: every app setting, one NAME=value per line. The release lists each missing required name and stops. |
| `SERVER_SETTINGS_EXTRA` | Yes | Optional server-release fallback secret, one NAME=value per line. Unset contributes no settings. Overrides repository variables; SERVER_SETTINGS takes precedence. Named release secrets retain their existing precedence. Engine switches are refused here, as in SERVER_SETTINGS. |
| `SERVER_A_AGE_RECIPIENT` | No | server-release variable: server a's age public key, printed at the end of its bootstrap. The release stops before encrypting anything and names it. |
| `SERVER_B_AGE_RECIPIENT` | No | server-release variable: server b's age public key, printed at the end of its bootstrap. The release stops before encrypting anything and names it. |
| `SERVER_GPU_AGE_RECIPIENT` | No | server-release variable: the GPU server's age public key, printed at the end of its bootstrap. With TERVOR_GPU_SERVER true, the release stops and names it. |
| `SERVER_STEERING` | No | server-release variable. Uses off: server a while it is healthy, server b the moment it is not (failover). random spreads traffic over both. |
| `ZA_ON_SERVERS` | No | In SERVER_SETTINGS. Founder, 7 Dec 2026: ZA (za.tervory.com) runs on servers a and b, so unset means true. `false` leaves the ZA stack (compose profile za) off. Any other value stops the release. |
| `ZA_POSTGRES_USER` | No | In SERVER_SETTINGS. Defaults to tervory. |
| `ZA_POSTGRES_PASSWORD` | Yes | In SERVER_SETTINGS. With ZA on, the release stops and names it. |
| `ZA_POSTGRES_DB` | No | In SERVER_SETTINGS. Defaults to tervory. |
| `ZA_QDRANT_API_KEY` | Yes | In SERVER_SETTINGS. With ZA on, the release stops and names it. |
| `ZA_AGENT_DB_PASSWORD_ZENAS` | Yes | In SERVER_SETTINGS: the ZA Zenas room's database password. With ZA on, the release stops and names it. |
| `ZA_CHASSIS_ADMIN_DATABASE_URL_ZENAS` | Yes | In SERVER_SETTINGS. Optional, as for the main Zenas room. |
| `SERVERS_LIVE` | No | Repository variable. Set it to `true` on server day, after the first release is healthy on both servers. Until then the scheduled watchdog, signed-in-check, engine-live-proof and engine-side-by-side runs stop green and open no issue; a run by hand still checks. It also holds back the automatic server deploy after each merge, so no deploy waits for your approval before then: the first release on server day is started by hand (server-release, op deploy). |
| `BACKUP_AGE_KEY` | Yes | Production environment secret, set once: the age identity that decrypts the R2 backups. server-release also derives the servers' database backup passphrase from it (DB_BACKUP_PASSPHRASE), so it never changes once the servers hold backups. server-release, restore-to-servers and restore-to-managed stop and name it. |
| `GHCR_PULL_TOKEN` | Yes | Required organisation secret, set once in Tervory-AI → Settings → Secrets and variables → Actions with repository access covering Tank. Use a classic PAT with only `read:packages`, owned by the organisation owner used for server pulls. Product image checks stop and name this secret if missing. Enter the same PAT once per server at the masked `sudo tervory-settings ghcr` prompt. |
| `GHCR_PULL_USER` | No | Set the bootstrap username to the GitHub login of the PAT owner. Actions discovers this login from the PAT unless the organisation variable supplies it. |
| `TANK_READ_TOKEN` | Yes | Organisation secret, set once. Contents read on tervory-tank only. Product CI needs it to fetch Tank's source at run time. |
| `TANK_LOCK_PR_TOKEN` | Yes | Secret in each product repo (tervory-tiger, -tisan, -skala, -tervor, -trigger, -zenas, -autumbra, -zinzan, -market-lab): opens Tank's products-lock pull request after an image builds. The image is built but no lock pull request opens. |
| `TANK_REVENDOR_TOKEN` | Yes | Organisation secret, set once. Used only by server-release op=rebuild-stale to send the tank-updated event to product repos. Needs Contents write on the product repos. server-release op=rebuild-stale stops and names it. |
| `BUILD_HISTORY_INGEST` | No | Tank setting, off by default. When `on`, Tank loads each published build-history run (approved Tervory repositories only) into tank.training_pairs. Off: runs stay in R2 and nothing is loaded. |
| `HF_DATASET_WRITE_TOKEN` | Yes | Production environment secret: a Hugging Face fine-grained token with write access to the private dataset Tervory-AI/tervory-build-history only. Unset: build-history runs are published to R2 only. |
| `BUILD_HISTORY_READ_TOKEN` | Yes | Production environment secret: a fine-grained GitHub token with read-only Contents, Pull requests and Actions on the approved Tervory-USA product repositories (ops/training/approved-projects.json). Unset: build history falls back to TANK_READ_TOKEN and reads tervory-tank only. |

### Monitoring (Grafana Cloud, off the servers)

| Name | Secret | When unset |
| --- | --- | --- |
| `ALERT_EMAIL` | No | monitoring variable: alert email addresses, separated by ";". Provisioning stops and names it. |
| `ALERT_ONCALL_URL` | Yes | monitoring secret: the Grafana IRM integration URL (push to the founder's phone). Required by default; unused with both `grafana_only=true` and `email_only=true` ([email-only mode](../../ops/servers/monitoring/README.md)). |
| `ALERT_WEBHOOK_URL` | Yes | Optional monitoring secret: another channel that takes Grafana's webhook. Left out of the contact point. |
| `CLOUDFLARE_ALERT_WEBHOOK_URL` | Yes | Optional monitoring secret: Grafana IRM webhook URL for Cloudflare's load balancer health alerts. Those alerts then go by email only. |
| `GRAFANA_CLOUD_ALLOY_TOKEN` | Yes | In SERVER_SETTINGS: Grafana Cloud access policy token with metrics:write and logs:write. The release lists it as missing and stops. |
| `GRAFANA_CLOUD_LOKI_URL` | No | In SERVER_SETTINGS: the stack's Loki push URL. The release lists it as missing and stops. |
| `GRAFANA_CLOUD_LOKI_USER` | No | In SERVER_SETTINGS: the stack's Loki user (a number). The release lists it as missing and stops. |
| `GRAFANA_CLOUD_PROM_URL` | No | In SERVER_SETTINGS: the stack's Prometheus remote write URL. The release lists it as missing and stops. |
| `GRAFANA_CLOUD_PROM_USER` | No | In SERVER_SETTINGS: the stack's Prometheus user (a number). The release lists it as missing and stops. |
| `GRAFANA_CLOUD_STACK_URL` | No | monitoring variable: https://<stack>.grafana.net. Provisioning stops and names it. |
| `GRAFANA_CLOUD_TOKEN` | Yes | monitoring secret: Grafana service account token (Admin), for provisioning only. Provisioning stops and names it. |

### Workers

| Name | Secret | When unset |
| --- | --- | --- |
| `TANK_KEY_WORKERS` | Yes | Configure for this product when launched. Tank cannot authenticate the room with this key. |

### Workspace

| Name | Secret | When unset |
| --- | --- | --- |
| `TANK_KEY_WORKSPACE` | Yes | Configure for this product when launched. Tank cannot authenticate the room with this key. |
| `ASSETS` | No | Workers binding in workspace/wrangler.jsonc (the OpenNext static files); wrangler sets it on deploy. Without it the Worker cannot serve pages or files. |
| `WORKSPACE_STATE` | No | Workers Durable Object binding in workspace/wrangler.jsonc; wrangler creates it on deploy. Without it each user's last view and waiting work are not kept. |
| `WORKSPACE_TENANTS` | No | Workers Durable Object binding in workspace/wrangler.jsonc; wrangler creates it on deploy. Without it waiting work is not paced or replayed per tenant. |
| `WORKSPACE_UPLOADS` | No | Workers R2 binding in workspace/wrangler.jsonc; workspace-deploy.yml creates the bucket with scripts/edge_provision.mjs. Without it waiting uploads are not kept. |
| `RIG_MODELS` | No | Workers R2 binding in workspace/wrangler.jsonc to Rig's bucket (tervory-rig), read only under its approved-model prefix. Serves app.tervory.com/rig-models/<sha256>.glb from Cloudflare's edge. Without it Rig's 3D models are served by Rig itself. |
| `RIG_3D_MODEL_BASE` | No | Defaults to https://app.tervory.com/rig-models in Rig's compose files. Set it empty to serve 3D models from Rig itself. |
| `WORKSPACE_WORK` | No | Workers Queue binding in workspace/wrangler.jsonc; workspace-deploy.yml creates the queues with scripts/edge_provision.mjs. Without it waiting work is not queued. |
| `XDG_CONFIG_HOME` | No | scripts/edge_smoke.mjs passes it to wrangler dev; workspace-deploy.yml sets it to the runner's temp folder. Unset, it uses .tmp/config in the checkout. |

### Workspace and regional routing

| Name | Secret | When unset |
| --- | --- | --- |
| `TANK_URL` | No | Workspace setup reports the missing Tank connection. |

### Zenas

| Name | Secret | When unset |
| --- | --- | --- |
| `AGENT_DB_PASSWORD_ZENAS` | Yes | The role provisioner cannot provision this room’s database password. |
| `TANK_KEY_ZENAS` | Yes | Configure for this product when launched. Tank cannot authenticate the room with this key. |
| `ZENAS_PII_KEY` | Yes | Zenas room readiness fails and identifier encryption is unavailable. |

## To switch on an engine feature

Configure only the integrations you plan to run. In particular, each model provider listed below is a separate route. Room brains also need the matching deployment profile and executor credential.

### Autumbra

| Name | Secret | When unset |
| --- | --- | --- |
| `AUTUMBRA_CLOUDFLARE_WEBHOOK_SECRET` | Yes | Operations that require this credential cannot authenticate. |
| `AUTUMBRA_EDGE_CREDENTIAL` | Yes | Enforce cannot use its configured edge control credential. |
| `AUTUMBRA_EDGE_WEBHOOK_SECRET` | Yes | Operations that require this credential cannot authenticate. |
| `AUTUMBRA_GOOGLE_PUSH_AUDIENCE` | No | Google Workspace alert delivery cannot validate the expected audience. |
| `AUTUMBRA_GOOGLE_PUSH_SERVICE_ACCOUNT` | No | Google Workspace alert delivery cannot validate its sender. |
| `AUTUMBRA_HEALTH_SECRET` | Yes | Operations that require this credential cannot authenticate. |
| `AUTUMBRA_HEALTH_URL` | No | The Enforce health observer has no approved site endpoint. |
| `AUTUMBRA_LIFECYCLE_KEY` | Yes | The lifecycle service cannot authenticate or provision the isolated room. |
| `AUTUMBRA_MAILBOX_WEBHOOK_SECRET` | Yes | Operations that require this credential cannot authenticate. |
| `AUTUMBRA_SMTP_FROM` | No | Mail delivery depends on the configured transport for this product. |
| `AUTUMBRA_SMTP_HOST` | No | Mail delivery depends on the configured transport for this product. |
| `AUTUMBRA_SMTP_PASSWORD` | Yes | Mail delivery depends on the configured transport for this product. |
| `AUTUMBRA_SMTP_USER` | No | Mail delivery depends on the configured transport for this product. |
| `AUTUMBRA_UNDO_TOKEN_SECRET` | Yes | Operations that require this credential cannot authenticate. |
| `CLOUDFLARE_API_TOKEN_ENFORCE` | Yes | Operations that require this credential cannot authenticate. |
| `ENFORCE_OSS_ARMED` | No | This switch does not enable or arm the feature. The service checks its other supported switch names. |
| `ENFORCE_OSS_ENABLED` | No | This switch does not enable or arm the feature. The service checks its other supported switch names. |
| `GHOST_BRAIN_ENABLED` | No | The corresponding worker, memory or model feature stays off. |
| `GHOST_ENFORCE_OSS_ENABLED` | No | This switch does not enable or arm the feature. The service checks its other supported switch names. |
| `GHOST_GITHUB_TOKEN` | Yes | Operations that require this credential cannot authenticate. |
| `GHOST_PATCH_PR_ENABLED` | No | Autumbra does not open code-fix draft pull requests. |
| `GHOST_WATCH_OSS_ENABLED` | No | This switch does not enable or arm the feature. The service checks its other supported switch names. |
| `GHOST_WRAITH_ENABLED` | No | This switch does not enable or arm the feature. The service checks its other supported switch names. |
| `SANDBOX_KEY_GHOST` | Yes | The corresponding brain and sandbox cannot authenticate executor requests. |
| `SITE_NAME` | No | The isolated Enforce or health observer cannot identify its site. |
| `TENANT_ID` | No | Per-tenant Enforce lacks its assigned tenant. |
| `WATCH_OSS_ENABLED` | No | This switch does not enable or arm the feature. The service checks its other supported switch names. |
| `WRAITH_ENABLED` | No | This switch does not enable or arm the feature. The service checks its other supported switch names. |
| `autumbra_enforce_armed` | No | This switch does not enable or arm the feature. The service checks its other supported switch names. |

### Base

| Name | Secret | When unset |
| --- | --- | --- |
| `ACCESS_BROWSER_KEY_BASE` | Yes | Authenticated access to the matching source or room browser is unavailable. |
| `BRAVE_API_KEY` | Yes | Base falls back to domain guesses for website discovery. |
| `CONTEXT_DEV_API_KEY` | Yes | Operations that require this credential cannot authenticate. |
| `FFL_TRANSFER_DECISION_URL` | No | Dealer transfer emails are not sent; the send returns mail_not_configured. HTTPS page that receives the dealer's Accept or Decline link. |
| `FFL_TRANSFER_LINK_KEY` | Yes | Dealer transfer emails are not sent; Accept and Decline links cannot be signed or checked. At least 32 characters. |
| `FFL_TRANSFER_REPLY_TO` | No | Transfer emails carry no Reply-To. JSON mapping of tenant UUID to that client's reply-to address. |
| `FFL_TRANSFER_SENDERS` | No | Dealer transfer emails are not sent for that client. JSON mapping of tenant UUID to that client's sender address; no default sender. |

### CLI releases

| Name | Secret | When unset |
| --- | --- | --- |
| `CLI_RELEASE_SIGNING_KEY` | Yes | The release workflow cannot sign or verify distribution artifacts. |
| `CLI_RELEASE_SIGNING_PUBLIC_KEY` | No | The release workflow cannot sign or verify distribution artifacts. |
| `OPLI_LIVE_CHECK_CREDENTIAL` | No | The OPLI live check stops before it starts and names the missing setting. |
| `OPLI_LIVE_CHECK_REPO` | No | The OPLI live check stops before it starts and names the missing setting. |
| `OPLI_LIVE_CHECK_TOKEN` | Yes | The OPLI live check stops before it starts and names the missing setting. |

### Deployment verification

| Name | Secret | When unset |
| --- | --- | --- |
| `LIVE_CHECK_PASSWORD` | Yes | Operations that require this credential cannot authenticate. |

### Email and founder report

| Name | Secret | When unset |
| --- | --- | --- |
| `FOUNDER_REPORT_TO` | No | The morning report has no recipient and sends no email. |
| `SMTP_FROM` | No | Mail delivery depends on the configured transport for this product. |
| `SMTP_HOST` | No | Mail delivery depends on the configured transport for this product. |
| `SMTP_PASSWORD` | Yes | Mail delivery depends on the configured transport for this product. |
| `SMTP_USER` | No | Mail delivery depends on the configured transport for this product. |

### GitHub Actions

| Name | Secret | When unset |
| --- | --- | --- |
| `FOUNDER_PUSH_URL` | Yes | The alert workflow files issues without sending a push notification. |
| `RADIX_DEPLOY_TENANT_ID` | No | The deployment or monitoring job cannot access its configured target. |

### LiteLLM and model providers

| Name | Secret | When unset |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |
| `ARCEE_API_KEY` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |
| `DASHSCOPE_API_KEY` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |
| `DEEPSEEK_API_KEY` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |
| `GEMINI_API_KEY` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |
| `HF_INFERENCE_TOKEN` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |
| `MINIMAX_API_KEY` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |
| `MISTRAL_API_KEY` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |
| `MOONSHOT_API_KEY` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |
| `OPENAI_API_KEY` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |
| `OPENROUTER_API_KEY` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |
| `PERPLEXITY_API_KEY` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |
| `SARVAM_API_KEY` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |
| `STEPFUN_API_KEY` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |
| `TINKER_API_KEY` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |
| `XAI_API_KEY` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |
| `ZAI_API_KEY` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |
| `ZA_LOCAL_API_KEY` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |

### Market Lab

| Name | Secret | When unset |
| --- | --- | --- |
| `ACCESS_BROWSER_KEY_MARKET_LAB` | Yes | Authenticated access to the matching source or room browser is unavailable. |
| `CENSUS_API_KEY` | Yes | Live requests that require this source credential are unavailable. |
| `EIA_API_KEY` | Yes | Live requests that require this source credential are unavailable. |
| `FRED_API_KEY` | Yes | Live requests that require this source credential are unavailable. |
| `LEGISCAN_API_KEY` | Yes | Keyed legislative data requests are unavailable in both Market Lab and Zenas. |
| `MARKET_LAB_BRAIN_ENABLED` | No | The corresponding worker, memory or model feature stays off. |
| `MARKET_LAB_MEMORY_ENABLED` | No | The corresponding worker, memory or model feature stays off. |
| `MARKET_LAB_SMTP_ALERT_ADDRESSES` | No | No tenant-specific alert recipient is available. |
| `MARKET_LAB_SMTP_FROM` | No | Mail delivery depends on the configured transport for this product. |
| `MARKET_LAB_SMTP_HOST` | No | Mail delivery depends on the configured transport for this product. |
| `MARKET_LAB_SMTP_PASSWORD` | Yes | Mail delivery depends on the configured transport for this product. |
| `MARKET_LAB_SMTP_USER` | No | Mail delivery depends on the configured transport for this product. |
| `NOAA_TOKEN` | Yes | Live requests that require this source credential are unavailable. |
| `SANDBOX_KEY_MARKET_LAB` | Yes | The corresponding brain and sandbox cannot authenticate executor requests. |
| `USPTO_API_KEY` | Yes | Live requests that require this source credential are unavailable. |

### Mobile

| Name | Secret | When unset |
| --- | --- | --- |
| `MOBILE_ANDROID_CERT_SHA256` | No | The public association document has no configured signing identity. |
| `MOBILE_APNS_KEY` | Yes | The corresponding mobile push provider cannot deliver notifications. |
| `MOBILE_APNS_KEY_ID` | No | The corresponding mobile push provider cannot deliver notifications. |
| `MOBILE_APNS_TEAM_ID` | No | The corresponding mobile push provider cannot deliver notifications. |
| `MOBILE_APPLE_TEAM_ID` | No | The public association document has no configured signing identity. |
| `MOBILE_FCM_SERVICE_ACCOUNT_JSON` | Yes | Android push delivery has no FCM credential. |

### Opli and Moot

| Name | Secret | When unset |
| --- | --- | --- |
| `MOOT_CONFIG_DIR` | No | The meeting deployment fails Compose validation. |
| `MOOT_CONFIG_GID` | No | The meeting deployment fails Compose validation. |
| `MOOT_INTERNAL_API_KEY` | Yes | Standalone Moot reports missing configuration and fails its readiness check. |
| `MOOT_JOURNAL_PATH` | No | Standalone Moot reports missing configuration and fails its readiness check. |
| `MOOT_LEGACY_API_KEY` | Yes | Standalone Moot reports missing configuration and fails its readiness check. |
| `MOOT_LEGACY_URL` | No | Standalone Moot reports missing configuration and fails its readiness check. |
| `MOOT_LIVEKIT_API_KEY` | Yes | Standalone Moot reports missing configuration and fails its readiness check. |
| `MOOT_LIVEKIT_API_SECRET` | Yes | Standalone Moot reports missing configuration and fails its readiness check. |
| `MOOT_LIVEKIT_PUBLIC_URL` | No | Standalone Moot reports missing configuration and fails its readiness check. |
| `MOOT_LIVEKIT_URL` | No | Standalone Moot reports missing configuration and fails its readiness check. |
| `MOOT_MUX_SIGNING_KEY_ID` | No | The corresponding meeting or signed-media operation lacks its configuration. |
| `MOOT_MUX_SIGNING_PRIVATE_KEY` | Yes | The corresponding meeting or signed-media operation lacks its configuration. |
| `MOOT_MUX_TOKEN_ID` | No | The corresponding meeting or signed-media operation lacks its configuration. |
| `MOOT_MUX_TOKEN_SECRET` | Yes | The corresponding meeting or signed-media operation lacks its configuration. |
| `MOOT_REGION` | No | The meeting deployment fails Compose validation. |
| `MOOT_TLS_CA_FILE` | No | The meeting deployment fails Compose validation. |
| `MOOT_TLS_CERT_FILE` | No | The meeting deployment fails Compose validation. |
| `MOOT_TLS_KEY_FILE` | No | The meeting deployment fails Compose validation. |
| `OPLI_MEMORY_ENABLED` | No | The corresponding worker, memory or model feature stays off. |

### Radix

| Name | Secret | When unset |
| --- | --- | --- |
| `ACCESS_BROWSER_KEY_RADIX` | Yes | Authenticated access to the matching source or room browser is unavailable. |
| `HIBP_API_KEY` | Yes | Live requests that require this source credential are unavailable. |
| `RADIX_BRAIN_ENABLED` | No | The corresponding worker, memory or model feature stays off. |
| `RADIX_MEMORY_ENABLED` | No | The corresponding worker, memory or model feature stays off. |
| `RADIX_SOURCE_CIPC_KEY` | Yes | Operations that require this credential cannot authenticate. |
| `RADIX_SOURCE_REGISTER_KEY` | Yes | Operations that require this credential cannot authenticate. |
| `SANDBOX_KEY_RADIX` | Yes | The corresponding brain and sandbox cannot authenticate executor requests. |

### Rig

| Name | Secret | When unset |
| --- | --- | --- |
| `TAX_REPORTING_ENABLED` | No | Enables the signed tax order receiver when set to true. |
| `TAX_REFRESH_ENABLED` | No | Local sales tax rates from official state files, read at start-up and each quarter. On unless set to `false`. Nothing to supply. |
| `ACCESS_BROWSER_KEY_RIG` | Yes | Authenticated access to the matching source or room browser is unavailable. |
| `RIG_3D_PRICE_ID` | No | The paid Rig 3D add-on is unavailable. |
| `RIG_ADMIN_KEY` | Yes | Operations that require this credential cannot authenticate. |
| `RIG_BRAIN_ENABLED` | No | The corresponding worker, memory or model feature stays off. |
| `RIG_FORGE_STUDIO` | No | Defaults to on; empty also keeps studio media enabled. Only `off` skips it. |
| `RIG_FORGE_TRELLIS_ENABLED` | No | The corresponding worker, memory or model feature stays off. |
| `RIG_LOCATE_HOLD_SECRET` | Yes | Locate refuses to confirm a hold. |
| `RIG_LOCATE_ORDER_MODE` | No | Locate records no supplier order. |
| `RIG_MEMORY_ENABLED` | No | The corresponding worker, memory or model feature stays off. |
| `RIG_OFFLINE_BOX_DATA_DIR` | No | The box uses its default local journal directory. |
| `RIG_OFFLINE_BOX_ENABLED` | No | The offline box and its cloud sync receiver stay off. |
| `RIG_OFFLINE_BOX_ID` | No | An enabled offline box cannot start without its identity. |
| `RIG_OFFLINE_BOX_KEY_DIR` | No | The box cannot sign store updates without its mounted key directory. |
| `RIG_OFFLINE_BOX_MANIFEST` | No | The box cannot load its configured stores. |
| `RIG_OFFLINE_BOX_REGISTRY` | Yes | The receiver has no registered boxes and refuses their uploads. |
| `RIG_OFFLINE_BOX_SYNC_URL` | No | The box keeps updates locally without sending them. |
| `RIG_TAX_REPORTS` | No | Rig leaves paid-order tax reporting off. |
| `RIG_RETAILER_KEY` | Yes | Retailer requests cannot authenticate. The store Compose template requires it. |
| `RIG_ROOM_DB_PASSWORD` | Yes | Compose rejects the store deployment. Supply a unique credential for each store. |
| `RIG_SUPPLY_API_KEY_*` | Yes | Authenticated access to the matching source or room browser is unavailable. |
| `RIG_SUPPLY_API_URL_*` | No | Authenticated access to the matching source or room browser is unavailable. |
| `RIG_TIGER_CHECK_KEY` | Yes | Operations that require this credential cannot authenticate. |
| `RIG_TIGER_URL` | No | The Rig-to-Tiger check has no configured destination. |
| `RIG_TRUSTED_PROXY_CIDRS` | No | Shared Rig ignores forwarded headers. The isolated store deployment requires its ingress list. |
| `RIG_WIDGET_PUBLISHABLE_KEY` | No | The retailer embed lacks its restricted public key. Needed at retailer launch. |
| `SANDBOX_KEY_RIG` | Yes | The corresponding brain and sandbox cannot authenticate executor requests. |

### Shared room runtime

| Name | Secret | When unset |
| --- | --- | --- |
| `SANDBOX_KEY` | Yes | The corresponding brain and sandbox cannot authenticate executor requests. |

### Shared stores and room databases

| Name | Secret | When unset |
| --- | --- | --- |
| `CHASSIS_ADMIN_DATABASE_URL` | Yes | Room readiness requires this connection when the RLS admin role is configured. |
| `CHASSIS_ADMIN_DATABASE_URL_BASE` | Yes | Organisation secret, set once for base. Required when room RLS is enabled. |
| `CHASSIS_ADMIN_DATABASE_URL_MARKET_LAB` | Yes | Organisation secret, set once for market_lab. Required when room RLS is enabled. |
| `CHASSIS_ADMIN_DATABASE_URL_RADIX` | Yes | Organisation secret, set once for radix. Required when room RLS is enabled. |
| `CHASSIS_ADMIN_DATABASE_URL_RIG` | Yes | Organisation secret, set once for rig. Required when room RLS is enabled. |
| `CHASSIS_ADMIN_DATABASE_URL_TIGER` | Yes | Organisation secret, set once for tiger. Required when room RLS is enabled. |
| `CHASSIS_ADMIN_DATABASE_URL_TISAN` | Yes | Organisation secret, set once for tisan. Required when room RLS is enabled. |
| `CHASSIS_ADMIN_DATABASE_URL_TRIGGER` | Yes | Organisation secret, set once for trigger. Required when room RLS is enabled. |
| `CHASSIS_ADMIN_DATABASE_URL_ZENAS` | Yes | Organisation secret, set once for zenas. Required when room RLS is enabled. |
| `CHASSIS_RLS_ADMIN_ROLE` | No | Room readiness requires this role when the admin database connection is configured. |
| `REDIS_URL` | Yes | Operations that require this credential cannot authenticate. |

### Skala

| Name | Secret | When unset |
| --- | --- | --- |
| `SKALA_MEMORY_ENABLED` | No | The corresponding worker, memory or model feature stays off. |

### Storage and backups

| Name | Secret | When unset |
| --- | --- | --- |
| `R2_ACCESS_KEY_ID_BASE` | Yes | Storage operations using this owner’s credentials fail readiness. |
| `R2_ACCESS_KEY_ID_GHOST` | Yes | Storage operations using this owner’s credentials fail readiness. |
| `R2_ACCESS_KEY_ID_MARKET_LAB` | Yes | Storage operations using this owner’s credentials fail readiness. |
| `R2_ACCESS_KEY_ID_RADIX` | Yes | Storage operations using this owner’s credentials fail readiness. |
| `R2_ACCESS_KEY_ID_RIG` | Yes | Storage operations using this owner’s credentials fail readiness. |
| `R2_ACCESS_KEY_ID_TIGER` | Yes | Storage operations using this owner’s credentials fail readiness. |
| `R2_ACCESS_KEY_ID_TISAN` | Yes | Storage operations using this owner’s credentials fail readiness. |
| `R2_SECRET_ACCESS_KEY_BASE` | Yes | Storage operations using this owner’s credentials fail readiness. |
| `R2_SECRET_ACCESS_KEY_GHOST` | Yes | Storage operations using this owner’s credentials fail readiness. |
| `R2_SECRET_ACCESS_KEY_MARKET_LAB` | Yes | Storage operations using this owner’s credentials fail readiness. |
| `R2_SECRET_ACCESS_KEY_RADIX` | Yes | Storage operations using this owner’s credentials fail readiness. |
| `R2_SECRET_ACCESS_KEY_RIG` | Yes | Storage operations using this owner’s credentials fail readiness. |
| `R2_SECRET_ACCESS_KEY_TIGER` | Yes | Storage operations using this owner’s credentials fail readiness. |
| `R2_SECRET_ACCESS_KEY_TISAN` | Yes | Storage operations using this owner’s credentials fail readiness. |

### Tank

| Name | Secret | When unset |
| --- | --- | --- |
| `POSTHOG_PROJECT_API_KEY` | Yes | Tenant analytics cannot send events to the project. |
| `TANK_ADMIN_DATABASE_URL` | Yes | The restricted-role setup lacks its paired administrative connection. |
| `TANK_GITHUB_READ_TOKEN` | Yes | Repository reads, deployment history and Radix commit verification lack authenticated access. |
| `TANK_KEY_*` | Yes | Only used if an owning room is configured under this name. The room-specific key is unavailable. |
| `TANK_KEY_TEMPLATE` | Yes | Only used if an owning room is configured under this name. The room-specific key is unavailable. |
| `TANK_RLS_ADMIN_ROLE` | No | The restricted-role setup lacks its paired database role. |
| `TANK_DB_ROLES` | No | Servers set it on: Tank makes its tenant login and forces row-level security at start. |
| `TANK_DB_PASSWORD` | Yes | Derived by the server release; the servers' Tank cannot open its tenant login. |
| `AGENT_DB_ADMIN_PASSWORD_RIG` | Yes | Derived by the server release; the Rig room has no administrative login once RLS is on. |
| `ZA_HOSTED_MODELS` | No | No hosted models are declared for the ZA region. |

### Tank engine and tracing

| Name | Secret | When unset |
| --- | --- | --- |
| `ENGINE_C1_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_C4_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_C5_ALL_PROVIDERS_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_SEMANTIC_CALIBRATION_ENABLED` | No | Set to true for task-specific semantic cache cutoffs. Unset uses the existing cache policy. |
| `ENGINE_SEMANTIC_LIVE_TENANT` | No | A real client tenant on Tank. Its receipt is the only one the semantic proof may verify. |
| `ENGINE_SEMANTIC_LIVE_URL` | No | GitHub variable. HTTPS read-only endpoint on that client's site returning its real work receipt as JSON with a ledger_id. Until set, the client check is inactive. |
| `ENGINE_CODE_ADMISSION_CONCURRENT` | No | Uses the built-in engine limit or policy. |
| `ENGINE_CODE_ADMISSION_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_CODE_ADMISSION_PER_MINUTE` | No | Uses the built-in engine limit or policy. |
| `ENGINE_CODE_BUDGET_TOKENS` | No | Preflight applies no explicit platform cap for this budget. |
| `ENGINE_CODE_BUDGET_USD` | No | Preflight applies no explicit platform cap for this budget. |
| `ENGINE_CODE_DIFFS_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_CODE_FIX_MEMORY_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_CODE_GATE_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_CODE_OUTPUT_CAPS_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_CODE_PREFLIGHT_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_CODE_PROGRESS_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_CODE_ROLLBACK_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_CODE_SLICING_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_CODE_SPIN_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_CODE_SPIN_SLOTS` | No | Uses the built-in engine limit or policy. |
| `ENGINE_CODE_TENANT_CAPS_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_CODE_TOOL_LIMITS_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_I8_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_IDEMPOTENCY_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_IDEMPOTENCY_TTL_HOURS` | No | Uses the built-in engine limit or policy (72 hours). |
| `ENGINE_LARGE_URL` | No | The large local model rung stays unavailable. |
| `ENGINE_LEARNING_REPLAY_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_LEDGER_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_LEDGER_FEE_FLAT_USD` | No | Uses the built-in engine limit or policy. |
| `ENGINE_LEDGER_FEE_PLAN` | No | Uses the built-in engine limit or policy. |
| `ENGINE_LEDGER_FEE_SHARE` | No | Uses the built-in engine limit or policy. |
| `ENGINE_LOCAL_URL` | No | Both local model rungs stay unavailable. |
| `ENGINE_ROLLBACK_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_ROUTER_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_ROUTER_LATENCY_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_ROUTER_SERVE_TASK_TYPES` | No | The router stays in shadow mode for all task types. |
| `ENGINE_SHADOW_COVERAGE_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_SHARED_WORK_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_STATUS_NUMBERS_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_STRIPE_METERING_ENABLED` | No | The feature stays off until explicitly enabled. |
| `ENGINE_STRIPE_METER_EVENT` | No | No configured Stripe meter event is available. |
| `ENGINE_STRIPE_METER_KEY` | Yes | Dedicated restricted Stripe credential for customer lookup and meter submission on the owned server. |
| `LANGFUSE_CLICKHOUSE_PASSWORD` | Yes | The tracing stack lacks this service credential or bootstrap setting. |
| `LANGFUSE_ENCRYPTION_KEY` | Yes | The tracing stack lacks this service credential or bootstrap setting. |
| `LANGFUSE_HOST` | No | Tracing cannot deliver or attribute observations for the affected tenant. |
| `LANGFUSE_INIT_USER_EMAIL` | No | The tracing stack lacks its initial administrator configuration. |
| `LANGFUSE_INIT_USER_PASSWORD` | Yes | The tracing stack lacks its initial administrator configuration. |
| `LANGFUSE_NEXTAUTH_SECRET` | Yes | The tracing stack lacks this service credential or bootstrap setting. |
| `LANGFUSE_POSTGRES_PASSWORD` | Yes | The tracing stack lacks this service credential or bootstrap setting. |
| `LANGFUSE_REDIS_PASSWORD` | Yes | The tracing stack lacks this service credential or bootstrap setting. |
| `LANGFUSE_S3_ACCESS_KEY_ID` | No | The tracing stack lacks this service credential or bootstrap setting. |
| `LANGFUSE_S3_SECRET_ACCESS_KEY` | Yes | The tracing stack lacks this service credential or bootstrap setting. |
| `LANGFUSE_SALT` | Yes | The tracing stack lacks this service credential or bootstrap setting. |
| `LANGFUSE_TENANT_PROJECTS` | Yes | No tenant-scoped tracing credentials are available. |
| `LANGFUSE_TENANT_PROJECT_IDS` | No | Tracing cannot deliver or attribute observations for the affected tenant. |
| `LIVE_PROOF_CANDIDATE` | No | The live proof registers no extra graduation candidate; the engine's own cheaper rungs compete. |
| `LIVE_PROOF_DAILY_CAP_USD` | No | The live proof spends at most 0.50 US dollars a day. |
| `LIVE_PROOF_MODEL` | No | The live proof cannot start and its job fails, naming this setting. |
| `LIVE_PROOF_OTHER_TENANT` | No | The live proof cannot start and its job fails, naming this setting. |
| `LIVE_PROOF_TENANT` | No | The live proof cannot start and its job fails, naming this setting. |
| `SIDE_BY_SIDE_CASES_PER_PRODUCT` | No | The side-by-side comparison uses 5 prompts per product. |
| `SIDE_BY_SIDE_DAILY_CAP_USD` | No | The side-by-side comparison spends at most 1.00 US dollar a day. |
| `SIDE_BY_SIDE_FRONTIER_MODELS` | No | The side-by-side comparison cannot start and its job fails, naming this setting. |
| `TERVOR_BASE_BAKEOFF_MAX_USD` | No | The Tervor Code base bake-off refuses to run; Qwen3.8-27B stays the base. |
| `TERVOR_CONTINUOUS_ENABLED` | No | The corresponding worker, memory or model feature stays off. |
| `TERVOR_GOLD_JUDGES` | No | Waiting gold candidates and neutrality probes are not settled by model consensus. |
| `TERVOR_RETRAIN_ENABLED` | No | The corresponding worker, memory or model feature stays off. |
| `TERVOR_SERVING_ENABLED` | No | The corresponding worker, memory or model feature stays off. |
| `TERVOR_SPEND_MAX_USD_PER_DAY` | No | Continuous training reports not_configured and submits nothing. |
| `TERVOR_SPEND_MAX_USD_PER_RUN` | No | Continuous training reports not_configured and submits nothing. |

### Tiger

| Name | Secret | When unset |
| --- | --- | --- |
| `ACCESS_BROWSER_KEY_TIGER` | Yes | Authenticated access to the matching source or room browser is unavailable. |
| `SANDBOX_KEY_TIGER` | Yes | The corresponding brain and sandbox cannot authenticate executor requests. |
| `TIGER_BATCH_URL` | No | Tiger reports the batch service as unconfigured. |
| `TIGER_BRAIN_ENABLED` | No | The corresponding worker, memory or model feature stays off. |
| `TIGER_SMTP_ALERT_ADDRESSES` | No | No tenant-specific alert recipient is available. |
| `TIGER_SMTP_FROM` | No | Mail delivery depends on the configured transport for this product. |
| `TIGER_SMTP_HOST` | No | Mail delivery depends on the configured transport for this product. |
| `TIGER_SMTP_PASSWORD` | Yes | Mail delivery depends on the configured transport for this product. |
| `TIGER_SMTP_USER` | No | Mail delivery depends on the configured transport for this product. |

### Tisan

| Name | Secret | When unset |
| --- | --- | --- |
| `ACCESS_BROWSER_KEY_TISAN` | Yes | Authenticated access to the matching source or room browser is unavailable. |
| `FIGMA_TOKEN` | Yes | Operations that require this credential cannot authenticate. |
| `SANDBOX_KEY_TISAN` | Yes | The corresponding brain and sandbox cannot authenticate executor requests. |
| `TISAN_BRAIN_ENABLED` | No | The corresponding worker, memory or model feature stays off. |
| `TISAN_FIGMA_FILES` | No | Tisan has no permitted tenant-to-file mapping for live Figma reads. |
| `TISAN_GITHUB_TOKEN` | Yes | Operations that require this credential cannot authenticate. |
| `TISAN_SITES_REPO` | No | The publish pipeline lacks its configured sites repository. |

### Training and GPU jobs

| Name | Secret | When unset |
| --- | --- | --- |
| `HF_JOBS_NAMESPACE` | No | Rig cannot submit GPU jobs to the owning account. |
| `HF_JOBS_TOKEN` | Yes | Operations that require this credential cannot authenticate. |
| `HF_ORG` | No | Training has no configured destination organization. |
| `HF_TOKEN` | Yes | Operations that require this credential cannot authenticate. |
| `TRAINING_JOB_KEY` | Yes | Operations that require this credential cannot authenticate. |

### Trigger

| Name | Secret | When unset |
| --- | --- | --- |
| `ACCESS_BROWSER_KEY_TRIGGER` | Yes | Authenticated access to the matching source or room browser is unavailable. |
| `META_ACCESS_TOKEN` | Yes | Operations that require this credential cannot authenticate. |
| `SANDBOX_KEY_TRIGGER` | Yes | The corresponding brain and sandbox cannot authenticate executor requests. |
| `TRIGGER_BOT_HANDOVER_ADDRESSES` | No | The bot has no tenant recipient for a handover. |
| `TRIGGER_BRAIN_ENABLED` | No | The corresponding worker, memory or model feature stays off. |
| `TRIGGER_GOOGLE_OAUTH_CLIENT_ID` | No | The connector cannot identify or authenticate the affected account. |
| `TRIGGER_GOOGLE_OAUTH_CLIENT_SECRET` | Yes | The connector cannot identify or authenticate the affected account. |
| `TRIGGER_LINKEDIN_CLIENT_ID` | No | The connector cannot identify or authenticate the affected account. |
| `TRIGGER_LINKEDIN_CLIENT_SECRET` | Yes | The connector cannot identify or authenticate the affected account. |
| `TRIGGER_LINKEDIN_PAGES` | No | LinkedIn posts go out as the connected member only, not as a company page. |
| `TRIGGER_MEMORY_ENABLED` | No | The corresponding worker, memory or model feature stays off. |
| `TRIGGER_META_APP_ID` | No | The connector cannot identify or authenticate the affected account. |
| `TRIGGER_META_APP_SECRET` | Yes | The connector cannot identify or authenticate the affected account. |
| `TRIGGER_META_INSTAGRAM` | No | Instagram posts stay hand-posted; Facebook is unaffected. |
| `TRIGGER_X_CLIENT_ID` | No | The connector cannot identify or authenticate the affected account. |
| `TRIGGER_X_CLIENT_SECRET` | Yes | The connector cannot identify or authenticate the affected account. |
| `TRIGGER_TIKTOK_CLIENT_KEY` | No | TikTok posts stay hand-posted. |
| `TRIGGER_TIKTOK_CLIENT_SECRET` | Yes | TikTok posts stay hand-posted. |
| `TRIGGER_YOUTUBE_CLIENT_ID` | No | YouTube videos stay hand-posted. |
| `TRIGGER_YOUTUBE_CLIENT_SECRET` | Yes | YouTube videos stay hand-posted. |
| `TRIGGER_WHATSAPP_APP_SECRET` | Yes | The connector cannot identify or authenticate the affected account. |
| `TRIGGER_WHATSAPP_BINDINGS` | No | Incoming numbers lack tenant and timezone bindings. |
| `TRIGGER_WHATSAPP_TOKEN_*` | Yes | The connector cannot identify or authenticate the affected account. |
| `TRIGGER_WHATSAPP_TOKEN_CONNECTOR` | Yes | The connector cannot identify or authenticate the affected account. |
| `TRIGGER_WHATSAPP_VERIFY_TOKEN` | Yes | The connector cannot identify or authenticate the affected account. |

### Trigger CRM

| Name | Secret | When unset |
| --- | --- | --- |
| `ADMIN_PASSWORD` | Yes | Operations that require this credential cannot authenticate. |
| `DBPASSWORD` | Yes | Operations that require this credential cannot authenticate. |
| `EMAIL_HOST_PASSWORD` | Yes | Operations that require this credential cannot authenticate. |
| `SECRET_KEY` | Yes | Operations that require this credential cannot authenticate. |
| `TRIGGER_CRM_PAT_*` | Yes | The connector cannot identify or authenticate the affected account. |
| `TRIGGER_CRM_PAT_CONNECTOR` | Yes | The connector cannot identify or authenticate the affected account. |
| `TRIGGER_CRM_TENANT_BINDINGS` | No | No tenant-to-CRM organization and credential mapping is available. |
| `TRIGGER_CRM_INTAKE_FORMS` | No | Website forms cannot file leads or quotes in the CRM (the intake route answers 404 or 503). |
| `TRIGGER_CRM_INTAKE_KEY_*` | Yes | That site's form cannot file leads or quotes in the CRM. |
| `TRIGGER_CRM_INTAKE_KEY_CUSTOMNATION` | Yes | Custom Nation's quote form cannot file quotes in the CRM; quotes stay in the site's own list and email. |
| `TRIGGER_CRM_URL` | No | The connector cannot identify or authenticate the affected account. |
| `TRIGGER_PAYEE_PROOF_TENANT` | No | The post-release audit checks the real store selected in the server settings and GitHub variables. |
| `TRIGGER_PAYEE_PROOF_TOKEN` | Yes | The post-release audit requires a dedicated read-only proof credential in the server settings and GitHub secrets. |
| `TRIGGER_PAYEE_DIRECTORY_TOKEN` | Yes | Payee changes require read-only access to active project grants and verified admin email addresses. |
| `TRIGGER_BANK_TRANSFER_SENDERS` | No | Bank-transfer invoices need the store's own sender address (JSON, tenant to address); the option stays unavailable without it. |
| `TRIGGER_BANK_TRANSFER_WORDING` | No | Bank-transfer invoice and reminder emails need approved subject/body templates and a line template; the option stays unavailable without them. |
| `TRIGGER_BANK_FEED_PROVIDERS` | No | No read-only bank feed provider can be connected; statement import still posts payments. |
| `TRIGGER_BANK_TRANSFER_PROOF_TENANT` | No | The post-release bank-transfer check reads the real store selected in the server settings and GitHub variables. |
| `TRIGGER_BANK_TRANSFER_PROOF_TOKEN` | Yes | The post-release bank-transfer check requires a dedicated read-only proof credential in the server settings and GitHub secrets. |
| `TRIGGER_PAYEE_NOTICE_WORDING` | No | Payee changes require approved verify and alert email subject/body templates. Each body includes {change_id} and the verify body includes {code}. |

### Workers

| Name | Secret | When unset |
| --- | --- | --- |
| `GITHUB_APP_ID` | No | The worker lacks its GitHub App identity. |
| `GITHUB_APP_INSTALLATION_ID` | No | The worker cannot select its GitHub App installation. |
| `GITHUB_APP_PRIVATE_KEY` | Yes | The worker requires the mounted private key file to sign GitHub App requests. |

### Workspace and regional routing

| Name | Secret | When unset |
| --- | --- | --- |
| `TANK_API_KEY_US` | Yes | US homes and feeds requests cannot authenticate with their restricted key. |
| `TANK_API_KEY_ZA` | Yes | ZA homes and feeds requests cannot authenticate with their restricted key. |
| `TANK_CONTENT_API_KEY_US` | Yes | The corresponding regional content, homes or feeds connection is unavailable. |
| `TANK_CONTENT_API_KEY_ZA` | Yes | The corresponding regional content, homes or feeds connection is unavailable. |
| `TANK_HOMES_KEY` | Yes | Home-region assignment requests cannot authenticate. |
| `TANK_ACCESS_APP_NAME` | No | Organisation variable. Defaults to tervory-tank-api. |
| `TANK_ACCESS_SERVICE_TOKEN_ID` | No | Organisation variable. UUID of the one Workspace service token admitted at the Tank API host. Required to apply. |
| `TANK_ACCESS_CLIENT_ID` | Yes | Organisation credential bound to the Workspace Worker. Send as CF-Access-Client-Id. |
| `TANK_ACCESS_CLIENT_SECRET` | Yes | Organisation secret bound to the Workspace Worker. Send as CF-Access-Client-Secret. |
| `TANK_URL_US` | No | The corresponding regional content, homes or feeds connection is unavailable. |
| `TANK_URL_ZA` | No | The corresponding regional content, homes or feeds connection is unavailable. |
| `WORKSPACE_MEMORY_ENABLED` | No | The corresponding worker, memory or model feature stays off. |

### Workspace billing

| Name | Secret | When unset |
| --- | --- | --- |
| `STRIPE_PLAN_PRICE_IDS` | No | Workspace cannot offer configured plans. |
| `STRIPE_SECRET_KEY` | Yes | Server-side billing calls cannot authenticate. |
| `STRIPE_WEBHOOK_SECRET` | Yes | Webhook verification fails. |

### Zenas

| Name | Secret | When unset |
| --- | --- | --- |
| `CONGRESS_GOV_API_KEY` | Yes | Live requests that require this source credential are unavailable. |
| `COURTLISTENER_API_TOKEN` | Yes | Live requests that require this source credential are unavailable. |
| `ZENAS_EXTERNAL_CITATOR_ENABLED` | No | External citator off. Set to true to include treatment from the installed provider. |
| `GOVINFO_API_KEY` | Yes | Live requests that require this source credential are unavailable. |
| `LAWS_AFRICA_API_TOKEN` | Yes | Live requests that require this source credential are unavailable. |
| `NY_OPENLEG_API_KEY` | Yes | Live requests that require this source credential are unavailable. |
| `POOL_LOAD` | No | Live pool loading stays off. |
| `SANDBOX_KEY_ZENAS` | Yes | The corresponding brain and sandbox cannot authenticate executor requests. |
| `ZENAS_BRAIN_ENABLED` | No | The corresponding worker, memory or model feature stays off. |
| `ZENAS_MEMORY_ENABLED` | No | The corresponding worker, memory or model feature stays off. |
| `ZENAS_OWN_MODEL_KEY` | Yes | This provider or regional model route cannot authenticate. Other configured routes remain available. |
| `ZENAS_SMTP_ALERT_ADDRESSES` | No | No tenant-specific alert recipient is available. |
| `ZENAS_SMTP_FROM` | No | Mail delivery depends on the configured transport for this product. |
| `ZENAS_SMTP_HOST` | No | Mail delivery depends on the configured transport for this product. |
| `ZENAS_SMTP_PASSWORD` | Yes | Mail delivery depends on the configured transport for this product. |
| `ZENAS_SMTP_USER` | No | Mail delivery depends on the configured transport for this product. |

## Optional

### Autumbra

| Name | Secret | When unset |
| --- | --- | --- |
| `AUTUMBRA_AGENT_URL` | No | The consumer receives no configured setting. |
| `AUTUMBRA_ENFORCE_DROP_TANK_KEY` | No | The dogfood harness uses its normal credential isolation behavior. |
| `AUTUMBRA_FIXTURE_COMPOSE_ROOT` | No | Uses the consumer’s built-in fallback. |
| `AUTUMBRA_GUARDRAILS_ENABLED` | No | Uses the consumer’s built-in fallback. |
| `AUTUMBRA_HF_LIVE` | No | The Autumbra HF live proof stays off. |
| `AUTUMBRA_OSS_GUARD` | No | Uses the consumer’s built-in fallback. |
| `AUTUMBRA_OSS_VAULT` | No | Uses the consumer’s built-in fallback. |
| `AUTUMBRA_ROLE` | No | Uses the consumer’s built-in fallback. |
| `AUTUMBRA_SMTP_PORT` | No | Uses the mailer’s default port. |
| `AUTUMBRA_URL` | No | The consumer receives no configured setting. |
| `AUTUMBRA_WEEKLY_INTERVAL_SEC` | No | The consumer tries its next configured alternative. |
| `ENFORCE_DATA_VOLUME` | No | Compose passes an empty setting to the service. |
| `ENFORCE_DRAIN_INTERVAL_SEC` | No | The consumer tries its next configured alternative. |
| `ENFORCE_HOST` | No | Uses the consumer’s built-in fallback. |
| `ENFORCE_NETWORK_NAME` | No | Compose passes an empty setting to the service. |
| `ENFORCE_PORT` | No | Uses the consumer’s built-in fallback. |
| `GHOST_AGENT_URL` | No | The consumer receives no configured setting. |
| `GHOST_GUARDRAILS_ENABLED` | No | Uses the consumer’s built-in fallback. |
| `GHOST_URL` | No | The consumer receives no configured setting. |
| `GH_TOKEN` | Yes | Draft PR creation tries its other configured GitHub token names. |
| `PATCH_PR_ENABLED` | No | Uses the consumer’s built-in fallback. |
| `THREAT_PAYLOAD_QUEUE` | No | Uses the consumer’s built-in fallback. |
| `THREAT_PAYLOAD_QUEUE_ROOT` | No | The consumer tries its next configured alternative. |
| `THREAT_PAYLOAD_QUEUE_VOLUME` | No | Compose passes an empty setting to the service. |

### Base

| Name | Secret | When unset |
| --- | --- | --- |
| `BASE_AGENT_URL` | No | Uses the consumer’s built-in fallback. |
| `BASE_BRAIN_URL` | No | Uses the consumer’s built-in fallback. |
| `BASE_BROWSER_URL` | No | Uses the consumer’s built-in fallback. |
| `BASE_CTX_MAX_CREDITS` | No | Compose supplies the service default. |
| `BASE_MEMORY_CONTROL` | No | Compose supplies the service default. |
| `BASE_REFERENCE_FILE_URL` | No | Base has no founder-approved alternate reference file. |
| `BASE_ROOM_URL` | No | Uses the consumer’s built-in fallback. |
| `BASE_SANDBOX_URL` | No | Uses the consumer’s built-in fallback. |
| `BASE_URL` | No | The consumer receives no configured setting. |
| `CONTEXT_DEV_MAX_CREDITS` | No | Base uses its built-in trial credit ceiling. |

### Build and operations

| Name | Secret | When unset |
| --- | --- | --- |
| `MEMORY_TEST_DATABASE_URL` | Yes | The consuming database or broker client lacks this connection override. |

### CLI

| Name | Secret | When unset |
| --- | --- | --- |
| `TERVORY_CLI_VERSION` | No | Uses the consumer’s built-in fallback. |
| `TERVORY_NO_UPDATE_CHECK` | No | The Node consumer receives no override. |
| `TERVORY_WORKSPACE_URL` | No | The consumer tries its next configured alternative. |

### Deployment verification

| Name | Secret | When unset |
| --- | --- | --- |
| `LIVE_CHECK_CHROMIUM` | No | Uses the consumer’s built-in fallback. |
| `LIVE_CHECK_EMAIL` | No | Uses the consumer’s built-in fallback. |
| `LIVE_CHECK_PLAYWRIGHT_PATH` | No | Uses the consumer’s built-in fallback. |
| `SIGNED_IN_RECHECK_MS` | No | Uses the consumer’s built-in fallback. |

### Email and founder report

| Name | Secret | When unset |
| --- | --- | --- |
| `FOUNDER_REPORT_SMTP_FROM` | No | The report uses the corresponding shared SMTP setting. |
| `FOUNDER_REPORT_SMTP_HOST` | No | The report uses the corresponding shared SMTP setting. |
| `FOUNDER_REPORT_SMTP_PASSWORD` | Yes | The report uses the corresponding shared SMTP setting. |
| `FOUNDER_REPORT_SMTP_PORT` | No | The report uses the corresponding shared SMTP setting. |
| `FOUNDER_REPORT_SMTP_USER` | No | The report uses the corresponding shared SMTP setting. |
| `SMTP_PORT` | No | Uses the mailer’s default port. |

### GitHub Actions

| Name | Secret | When unset |
| --- | --- | --- |
| `AFTER` | No | The workflow supplies this input for its job. |
| `APP` | No | The workflow supplies this input for its job. |
| `APPLY` | No | The workflow supplies this input for its job. |
| `ARTIFACT_URL` | No | The workflow supplies this input for its job. |
| `BEFORE` | No | The workflow supplies this input for its job. |
| `BRANCH_CLEANUP_MODE` | No | The workflow supplies this input for its job. |
| `CI_PREPARE_RIG_TOOLS` | No | The workflow supplies this input for its job. |
| `DEPLOY_BUDGET_S` | No | The workflow supplies this input for its job. |
| `DEPLOY_PLAN` | No | The workflow supplies this input for its job. |
| `DEPLOY_RECORD` | No | The workflow supplies this input for its job. |
| `DIFF_BASE` | No | The workflow supplies this input for its job. |
| `DIFF_HEAD` | No | The workflow supplies this input for its job. |
| `ENVIRONMENT_NAME` | No | The workflow supplies this input for its job. |
| `EVENT_NAME` | No | The workflow supplies this input for its job. |
| `FORCE_FAIL` | No | The workflow supplies this input for its job. |
| `FOUNDER_LOGIN` | No | The diff gate uses its default founder login. |
| `GITHUB_EVENT_NAME` | No | The workflow supplies this input for its job. |
| `GITHUB_EVENT_PATH` | No | The workflow supplies this input for its job. |
| `GITHUB_OUTPUT` | No | The workflow supplies this input for its job. |
| `GITHUB_REPOSITORY` | No | The workflow supplies this input for its job. |
| `GITHUB_RUN_ID` | No | The workflow supplies this input for its job. |
| `GITHUB_SERVER_URL` | No | The workflow supplies this input for its job. |
| `GITHUB_SHA` | No | The workflow supplies this input for its job. |
| `GITHUB_STEP_SUMMARY` | No | The workflow supplies this input for its job. |
| `GITHUB_TOKEN` | Yes | The workflow supplies this input for its job. |
| `LAST_GREEN` | No | The workflow supplies this input for its job. |
| `LIMIT` | No | The workflow supplies this input for its job. |
| `MAIN_HEAD` | No | The workflow supplies this input for its job. |
| `MAX_HOLD_S` | No | The workflow supplies this input for its job. |
| `NAMES` | No | The workflow supplies this input for its job. |
| `PROJECT_UUID` | No | The workflow supplies this input for its job. |
| `RADIX_DEPLOY_TANK_KEY` | Yes | The deployment workflow maps the repository Tank credential into this job-local name. |
| `REGION` | No | The workflow supplies this input for its job. |
| `RENORMALISE_WAIT_SECONDS` | No | The workflow supplies this input for its job. |
| `ROLLBACK_TO` | No | The workflow supplies this input for its job. |
| `ROOM` | No | The workflow supplies this input for its job. |
| `SETTLE_S` | No | The workflow supplies this input for its job. |
| `SIGNED_IN_OUTPUT` | No | The workflow supplies this input for its job. |
| `SOURCE` | No | The workflow supplies this input for its job. |
| `SUITE_BUDGET_SCALE` | No | The workflow supplies this input for its job. |
| `SUITE_JUNIT_DIR` | No | The workflow supplies this input for its job. |
| `SUITE_MAX_WORKER_RESTART` | No | The workflow supplies this input for its job. |
| `SUITE_RESULT` | No | The workflow supplies this input for its job. |
| `SUITE_SHARD` | No | The workflow supplies this input for its job. |
| `SUITE_SHARDS` | No | The workflow supplies this input for its job. |
| `SUITE_TARGETS` | No | The workflow supplies this input for its job. |
| `SUITE_TEST_TIMEOUT` | No | The workflow supplies this input for its job. |
| `SUITE_WORKERS` | No | The workflow supplies this input for its job. |
| `TEST_TARGETS` | No | The workflow supplies this input for its job. |
| `ZA_OFFLINE` | No | The workflow supplies this input for its job. |

### Hermes

| Name | Secret | When unset |
| --- | --- | --- |
| `HERMES_EMBED_MODEL` | No | Compose supplies the service default. |
| `HERMES_HOME` | No | A direct lookup fails if execution reaches it without the setting. |
| `HERMES_URL` | No | Uses the consumer’s built-in fallback. |

### Host and toolchain

| Name | Secret | When unset |
| --- | --- | --- |
| `APPDATA` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `CI` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `DBUS_SESSION_BUS_ADDRESS` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `DISPLAY` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `HOME` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `HTTPS_PROXY` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `HTTP_PROXY` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `LANG` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `LC_ALL` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `LD_LIBRARY_PATH` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `LOCALAPPDATA` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `LOGNAME` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `NODE_ENV` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `NODE_EXTRA_CA_CERTS` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `NODE_OPTIONS` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `NO_PROXY` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `PATH` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `PYTEST_CURRENT_TEST` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `PYTEST_XDIST_WORKER` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `PYTHONPATH` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `SSH_AUTH_SOCK` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `SSL_CERT_FILE` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `SystemRoot` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `TMPDIR` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `TZ` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `USER` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `USERPROFILE` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `WAYLAND_DISPLAY` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `XDG_RUNTIME_DIR` | No | Inherited from the running process when available. Leave the founder setting blank. |
| `npm_execpath` | No | Inherited from the running process when available. Leave the founder setting blank. |

### LiteLLM and model providers

| Name | Secret | When unset |
| --- | --- | --- |
| `LITELLM_CONFIG` | No | The consumer receives no configured setting. |
| `LITELLM_URL` | No | Uses the consumer’s built-in fallback. |

### Market Lab

| Name | Secret | When unset |
| --- | --- | --- |
| `FEEDS_DATABASE_URL` | Yes | The consuming database or broker client lacks this connection override. |
| `FEEDS_FIXTURES` | No | The consumer tries its next configured alternative. |
| `MARKET_LAB_AGENT_URL` | No | The consumer receives no configured setting. |
| `MARKET_LAB_SMTP_PORT` | No | Uses the mailer’s default port. |
| `MARKET_LAB_URL` | No | The consumer receives no configured setting. |

### Mobile

| Name | Secret | When unset |
| --- | --- | --- |
| `MOBILE_APNS_ENVIRONMENT` | No | APNs uses its production endpoint. |

### Opli and Moot

| Name | Secret | When unset |
| --- | --- | --- |
| `MOOT_MUX_DAILY_UPLOAD_CAP` | No | The meeting service applies its built-in daily upload cap. |
| `MOOT_MUX_UPLOAD_RATE_PER_MIN` | No | The meeting service applies its built-in upload rate limit. |
| `MOOT_RUNTIME_URL` | No | The Node consumer receives no override. |
| `OPLI_AGENT_URL` | No | The consumer receives no configured setting. |
| `OPLI_URL` | No | The consumer receives no configured setting. |

### Radix

| Name | Secret | When unset |
| --- | --- | --- |
| `CHECKOV_BIN` | No | Uses the consumer’s built-in fallback. |
| `GITLEAKS_BIN` | No | Uses the consumer’s built-in fallback. |
| `RADIX_AGENT_URL` | No | The consumer receives no configured setting. |
| `RADIX_ALLOWED_HOSTS` | No | Uses the consumer’s built-in fallback. |
| `RADIX_EGRESS_POLICY` | No | Uses the consumer’s built-in fallback. |
| `RADIX_EGRESS_PROXY` | No | Uses the consumer’s built-in fallback. |
| `RADIX_EGRESS_REVOKED` | No | Uses the consumer’s built-in fallback. |
| `RADIX_GATEWAY_ADMIN_DATABASE_URL` | Yes | The consuming database or broker client lacks this connection override. |
| `RADIX_GATEWAY_RLS_ADMIN_ROLE` | No | Compose supplies the service default. |
| `RADIX_OSV_DIR` | No | Uses the consumer’s built-in fallback. |
| `RADIX_URL` | No | The consumer receives no configured setting. |
| `RADIX_USE_SYSTEM_TOOLS` | No | Uses the consumer’s built-in fallback. |
| `SEMGREP_BIN` | No | Uses the consumer’s built-in fallback. |

### Rig

| Name | Secret | When unset |
| --- | --- | --- |
| `AGENT_RIG_URL` | No | Uses the consumer’s built-in fallback. |
| `CUDA_HOME` | No | A direct lookup fails if execution reaches it without the setting. |
| `FORGE_DATA_DIR` | No | Uses the consumer’s built-in fallback. |
| `FORGE_JOB_ID` | No | A direct lookup fails if execution reaches it without the setting. |
| `FORGE_RETENTION_SECONDS` | No | Compose supplies the service default. |
| `FORGE_TENANT_ID` | No | A direct lookup fails if execution reaches it without the setting. |
| `FORGE_TRANSFERS` | No | A direct lookup fails if execution reaches it without the setting. |
| `RIG_AGENT_URL` | No | Uses the consumer’s built-in fallback. |
| `RIG_BRAIN_URL` | No | Compose supplies the service default. |
| `RIG_BROWSER_URL` | No | Uses the consumer’s built-in fallback. |
| `RIG_FORGE_TOOL_ROOT` | No | Uses the consumer’s built-in fallback. |
| `RIG_LOCATE_HOLD_SECONDS` | No | Locate uses its default confirmation-hold lifetime. |
| `RIG_LOCATE_OUTBOX_DIR` | No | Uses the consumer’s built-in fallback. |
| `RIG_QUOTE_FLOWS` | No | Compose supplies the service default. |
| `RIG_QUOTE_RETENTION_DAYS` | No | Rig applies its normal quote and contact retention period. |
| `RIG_RECALL_TOKEN_BUDGET` | No | Uses the consumer’s built-in fallback. |
| `RIG_ROOM_DATA_VOLUME` | No | Supplied by the store lifecycle when it creates the room. |
| `RIG_ROOM_DB_VOLUME` | No | Supplied by the store lifecycle when it creates the room. |
| `RIG_ROOM_NAME` | No | Supplied by the store lifecycle when it creates the room. |
| `RIG_ROOM_NETWORK` | No | Supplied by the store lifecycle when it creates the room. |
| `RIG_ROOM_TENANT` | No | Supplied by the store lifecycle when it creates the room. |
| `RIG_SANDBOX_URL` | No | Uses the consumer’s built-in fallback. |
| `RIG_SEARCH_RECALL_DAYS` | No | Rig applies its standard saved-search reuse and cleanup window. |
| `RIG_TEST_DATABASE_URL` | Yes | The consuming database or broker client lacks this connection override. |
| `RIG_URL` | No | The consumer receives no configured setting. |
| `RIG_WIDGET_DIR` | No | Uses the consumer’s built-in fallback. |

### Shared room runtime

| Name | Secret | When unset |
| --- | --- | --- |
| `ACCESS_GATEWAY_URL` | No | Uses the consumer’s built-in fallback. |
| `ACCESS_ROOM` | No | Uses the consumer’s built-in fallback. |
| `AGENT_DB_PASSWORD_TEMPLATE` | Yes | The reference room’s database role has no provisioned password. |
| `AGENT_NAME` | No | Uses the consumer’s built-in fallback. |
| `BRAIN_ROOM` | No | Uses the consumer’s built-in fallback. |
| `BROWSER_DATA_DIR` | No | Uses the consumer’s built-in fallback. |
| `BROWSER_HOST` | No | Uses the consumer’s built-in fallback. |
| `BROWSER_PROXY_URL` | Yes | The browser has no proxy override. Treat a URL containing credentials as secret. |
| `DOMAIN_INTERVAL_S` | No | The consumer tries its next configured alternative. |
| `SANDBOX_WORK_DIR` | No | Uses the consumer’s built-in fallback. |
| `TANK_KEY` | Yes | Room-local alias supplied from its dedicated Tank key. Without it authenticated room calls fail. |

### Shared stores and room databases

| Name | Secret | When unset |
| --- | --- | --- |
| `DATABASE_URL` | Yes | Supplied to Tank and rooms by Compose. A service started independently needs its own database connection. |
| `POSTGRES_DB` | No | Compose uses its default database name. |
| `POSTGRES_USER` | No | Compose uses its default database role. |
| `QDRANT_URL` | No | Uses the consumer’s built-in fallback. |
| `SEARXNG_URL` | No | Uses the consumer’s built-in fallback. |

### Site

| Name | Secret | When unset |
| --- | --- | --- |
| `NEXT_TELEMETRY_DISABLED` | No | The Node consumer receives no override. |
| `RELEASE_RATE_PER_IP` | No | Staging and production supply 10 per IP per window. |
| `RELEASE_RATE_PER_ADDRESS` | No | Staging and production supply 3 per address per window. |
| `RELEASE_RATE_WINDOW_SECONDS` | No | Staging and production supply a 3600-second window. |
| `RELEASE_CONFIRMATION_TTL_SECONDS` | No | Staging and production supply an 86400-second lifetime. |
| `RELEASE_CONFIRMATION_ENABLED` | No | The D9 widget, Siteverify and confirmation endpoint are off. |
| `RELEASE_CONFIRMATION_KEY` | Yes | Confirmation links cannot be issued or redeemed. |
| `TURNSTILE_SITE_KEY` | No | Server-side Turnstile verification is off. |
| `TURNSTILE_SECRET_KEY` | Yes | Server-side Turnstile verification is off. |

### Skala

| Name | Secret | When unset |
| --- | --- | --- |
| `SKALA_AGENT_URL` | No | The consumer receives no configured setting. |
| `SKALA_FINISH_PATCH` | No | A direct lookup fails if execution reaches it without the setting. |
| `SKALA_GATE4_PATCH` | No | A direct lookup fails if execution reaches it without the setting. |
| `SKALA_GATE5_PATCH` | No | A direct lookup fails if execution reaches it without the setting. |
| `SKALA_URL` | No | The consumer receives no configured setting. |
| `SKILLS_DIR` | No | Uses the consumer’s built-in fallback. |

### Storage and backups

| Name | Secret | When unset |
| --- | --- | --- |
| `PGSSLCERT` | No | The backup job leaves this TLS client option to PostgreSQL tooling. |
| `PGSSLKEY` | No | The backup job leaves this TLS client option to PostgreSQL tooling. |
| `PGSSLMODE` | No | The backup job leaves this TLS client option to PostgreSQL tooling. |
| `PGSSLROOTCERT` | No | The backup job leaves this TLS client option to PostgreSQL tooling. |
| `R2_BUCKET` | No | Uses the bucket derived from the owning room. |
| `HYPERDRIVE_DATABASE_URL` | Yes | The restore workflow's Hyperdrive job stops; nothing is created. |
| `RESTORE_QDRANT_API_KEY` | Yes | The restore sends no Qdrant API key (loopback or keyless Qdrant only). |
| `RESTORE_QDRANT_URL` | No | A restore of a backup holding Qdrant snapshots stops in preflight unless run with qdrant=skip. |
| `TARGET_DATABASE_URL` | Yes | Only for restore-to-managed (a restore into an outside Postgres, kept for a restore test). Not needed on server day: the servers run their own database and restore-to-servers moves the backups in. The restore workflow stops in preflight; nothing is written. |
| `IDENTITY_TARGET_DATABASE_URL` | Yes | Only for restore-to-managed, as TARGET_DATABASE_URL: the outside identity database owner URL. Not needed on server day. |
| `IMAGE_MAIN_R2_BACKUP` | No | Set by the release (signed image by commit and digest); never set by hand. Compose refuses to start the backup and qdrant-follow without it. |
| `DB_STANZA` | No | Set by the production compose (main, or za for ZA); never set by hand. The database guard uses main. |
| `DB_TICK_S` | No | Uses the guard's built-in fallback (15 s between lease checks). Only the restore drill shortens it. |
| `DB_LEASE_S` | No | Uses the guard's built-in fallback (300 s lease). Only the restore drill shortens it. |
| `DB_SKEW_S` | No | Uses the guard's built-in fallback (60 s clock margin before a takeover). Only the restore drill shortens it. |
| `DB_FENCE_S` | No | Uses the guard's built-in fallback (120 s without renewing before the primary stops taking writes). Only the restore drill shortens it. |
| `DB_BACKUP_HOUR_UTC` | No | Uses the guard's built-in fallback (the full backup at 02:00 UTC). |
| `PGDATA` | No | Set by the database image; never set by hand. |
| `PGBACKREST_REPO1_PATH` | No | Set by the production compose (/servers-db/main or /servers-db/za); never set by hand. The database guard stops without it. |
| `PGBACKREST_REPO1_S3_BUCKET` | No | Set by the production compose (tervory-uploads, or tervory-zenas-za for ZA); never set by hand. |
| `PGBACKREST_REPO1_S3_ENDPOINT` | No | Set by the production compose from R2_ACCOUNT_ID; never set by hand. The database waits for R2 without it. |
| `PGBACKREST_REPO1_S3_KEY` | Yes | Set by the production compose from the R2 key of its bucket; never set by hand. |
| `PGBACKREST_REPO1_S3_KEY_SECRET` | Yes | Set by the production compose from the R2 key of its bucket; never set by hand. |
| `PGBACKREST_REPO1_S3_REGION` | No | Set by the database image (auto, as R2 expects). |
| `PGBACKREST_REPO1_STORAGE_CA_FILE` | No | Uses the system certificates. Only the restore drill sets it, for its local S3. |
| `PGBACKREST_REPO1_STORAGE_PORT` | No | Uses 443. Only the restore drill sets it, for its local S3. |
| `SERVERS_DB_DRILL` | No | The two-server database drill is skipped. The servers-db workflow sets it to 1. |
| `SERVERS_DB_IMAGE` | No | The drill uses the image the servers-db workflow builds (tervory-db:drill). |

### Tank

| Name | Secret | When unset |
| --- | --- | --- |
| `GIT_SHA` | No | Compose supplies the service default. |
| `POSTHOG_HOST` | No | Uses the built-in ingestion host. |
| `SOURCE_COMMIT` | No | Uses the consumer’s built-in fallback. |
| `TANK_BACKGROUND_WAIT_S` | No | Uses the consumer’s built-in fallback. |
| `TANK_BATCH_MIN` | No | Uses the consumer’s built-in fallback. |
| `TANK_BENCH_MAX_USD` | No | The consumer tries its next configured alternative. |
| `BENCH_CURSOR_BIN` | No | Optional path to the installed Cursor CLI for the OPLI benchmark. |
| `BENCH_SPEND_MAX_USD_PER_RUN` | No | Maximum accepted spend for a benchmark run. A missing value prevents paid rounds. |
| `BENCH_TASKS` | No | Optional task IDs or task count for the pinned benchmark. |
| `OPLI_BENCH_TEST_PYTHON_BIN` | No | Set by OPLI's macOS benchmark setup in CI; the folder of the prepared Python the benchmark tests score with. Leave unset. |
| `CURSOR_API_KEY` | Yes | Optional Cursor benchmark credential. Omit to leave the Cursor arm inactive. |
| `TANK_BUILD_TENANTS` | No | Only the platform tenant can use build-only models. |
| `TANK_CACHE_TTL_S` | No | Uses the consumer’s built-in fallback. |
| `TANK_DEEPEVAL_PYTHON` | No | Uses the consumer’s built-in fallback. |
| `TANK_GIT_SHA` | No | Uses the consumer’s built-in fallback. |
| `TANK_KEY_AUTUMBRA` | Yes | The Autumbra alias cannot attach signed user context through this lookup. Existing Ghost room wiring uses TANK_KEY_GHOST. |
| `TANK_KEY_FILE` | No | The task container needs its mounted key path. Direct task startup fails without it. |
| `TANK_KEY_HERMES` | Yes | The generic assertion verifier can fall back to the room key. Callers that supply a signing key bypass this lookup. |
| `TANK_PROVIDER_ALLOW` | No | No additional per-tenant provider allowlist is applied. |
| `TANK_ROUTELLM_PATH` | No | Uses the consumer’s built-in fallback. |
| `TANK_PAID_MAX_CONCURRENT` | No | Blank disables the shared limit on simultaneous paid gateway dispatches per tenant. |
| `TANK_SHADOW_BUDGET_USD` | No | Uses the consumer’s built-in fallback. |
| `TANK_SKILL_TEMP_SWEEP` | No | Uses the consumer’s built-in fallback. |

### Tank engine and tracing

| Name | Secret | When unset |
| --- | --- | --- |
| `LANGFUSE_ENABLED` | No | With a configured host, tracing uses its normal enabled behavior. |
| `LANGFUSE_OUTBOX_PATH` | No | Uses the tracing service’s default location. |
| `LANGFUSE_UI_URL` | No | Uses the tracing service’s default location. |
| `TERVOR_RETRAIN_PLAN` | No | Uses the consumer’s built-in fallback. |
| `TERVOR_TRAIN_BUNDLE_PATH` | No | The consumer receives no configured setting. |
| `USE_DDTRACE` | No | Uses the consumer’s built-in fallback. |

### Tervor GPU server (Hetzner GEX, ops/servers role gpu)

Off by default. Order the GEX box, paste its user-data (render_user_data.py --role gpu), set `TERVOR_GPU_SERVER`, `VLLM_VERSION` and `SERVER_GPU_AGE_RECIPIENT`, run server-release with op=cloudflare-apply and then op=deploy with servers=gpu. Serving starts only when `TERVOR_GPU_SERVING_ENABLED` is true and the base and adapters are pinned (`python tervor_gpu.py settings` in Tank prints `TERVOR_GPU_BASE`, `TERVOR_GPU_DRAFT` and `TERVOR_GPU_ADAPTERS`).

| Name | Secret | When unset |
| --- | --- | --- |
| `IMAGE_VLLM` | No | Set by the release (the official vLLM image at VLLM_VERSION, by digest); never set by hand. Compose refuses to start the GPU services without it. |
| `TERVOR_GPU_ACCESS_CLIENT_ID` | Yes | In SERVER_SETTINGS (a Cloudflare Access service token made in the dashboard). The GPU relay on servers a and b stops and names it; LiteLLM's GPU rows fail over to the next rung. |
| `TERVOR_GPU_ACCESS_CLIENT_SECRET` | Yes | In SERVER_SETTINGS, with the client id. The GPU relay stops and names it. |
| `TERVOR_GPU_ADAPTERS` | No | In SERVER_SETTINGS, printed from the registry pins. No adapter is loaded or put on the LiteLLM roster. |
| `TERVOR_GPU_API_KEY` | Yes | In SERVER_SETTINGS (vLLM's own bearer key, shared by LiteLLM). vLLM refuses to start without it. |
| `TERVOR_GPU_BASE` | No | In SERVER_SETTINGS, printed from the founder's base pin. The GPU services refuse to start and name it. |
| `TERVOR_GPU_DRAFT` | No | In SERVER_SETTINGS, printed from the draft pin ({} when none). Speculative decoding with a draft model refuses to start. |
| `TERVOR_GPU_HF_TOKEN` | Yes | In SERVER_SETTINGS (Hugging Face, read-only). Only public artifacts can be downloaded. |
| `TERVOR_GPU_HOST` | No | Compose uses tervor-gpu.tervory.com (the GPU tunnel host behind Access). |
| `TERVOR_GPU_MAX_LORAS` | No | Compose uses 8 adapters on the GPU at once (more stay ready on disk). |
| `TERVOR_GPU_MAX_LORA_RANK` | No | Compose uses 64 (8, 16, 32, 64, 128 or 256). |
| `TERVOR_GPU_MAX_MODEL_LEN` | No | Compose uses 32768 tokens per request. |
| `TERVOR_GPU_MAX_NUM_SEQS` | No | Compose uses 64 requests batched together. |
| `TERVOR_GPU_MEMORY_UTILIZATION` | No | Compose uses 0.90 of the GPU memory (0.5 to 0.95). |
| `TERVOR_GPU_QUANTIZATION` | No | Weights load as the base was published (fp8, awq, awq_marlin, gptq, gptq_marlin, compressed-tensors or bitsandbytes when set). |
| `TERVOR_GPU_SERVER` | No | server-release variable, true once the GEX box is ordered. The GPU server is left out of the Cloudflare plan and the release. |
| `TERVOR_GPU_SERVING_ENABLED` | No | Tank, LiteLLM and the GPU server serve no Tervor adapter; the GPU services and the relay do not start. |
| `TERVOR_GPU_SPECULATIVE` | No | Compose uses off (ngram needs no second model; draft needs TERVOR_GPU_DRAFT). |
| `TERVOR_GPU_SPECULATIVE_TOKENS` | No | Compose uses 4 speculative tokens per step (1 to 10). |
| `VLLM_VERSION` | No | server-release variable (a vLLM release tag, like v0.11.0). With TERVOR_GPU_SERVER true, the release stops and names it. |

### Tests and acceptance

| Name | Secret | When unset |
| --- | --- | --- |
| `AGENT1_CONTAINER_IMAGES` | No | The test runner receives no override for this check. |
| `AGENT1_HERMES_IMAGE` | No | The test harness must supply this before the affected check can run. |
| `AGENT1_PILOT` | No | The test runner receives no override for this check. |
| `AGENT1_PILOT_OUTPUT` | No | The check uses its built-in test configuration. |
| `AGENT1_PUBLIC_RENDER` | No | The test runner receives no override for this check. |
| `AUTUMBRA_A2_CI_PROBE` | No | The test runner receives no override for this check. |
| `AUTUMBRA_PUBLIC_PROOF_DIR` | No | The test harness must supply this before the affected check can run. |
| `BASE_ACCEPTANCE_ROW` | No | The test runner receives no override for this check. |
| `BASE_ATF_FIXTURE_CASE` | No | The test harness must supply this before the affected check can run. |
| `BASE_ATF_READ_LOG` | No | The test harness must supply this before the affected check can run. |
| `BASE_AUDIT_PROOF_DIR` | No | The test runner receives no override for this check. |
| `BASE_PROOF_OUTPUT` | No | The test harness must supply this before the affected check can run. |
| `BASE_PROOF_WORKSPACE_URL` | No | The check uses its built-in test configuration. |
| `BASE_RELIABILITY_PROOF_DIR` | No | The test runner receives no override for this check. |
| `BASE_TEST_DATABASE_URL` | Yes | The test harness must supply this before the affected check can run. |
| `BASE_TEST_PLAYWRIGHT` | No | The check uses its built-in test configuration. |
| `BASE_TRIAL_PREVIEW_DIR` | No | The test runner receives no override for this check. |
| `BROWSER_EXECUTABLE` | No | The check uses its built-in test configuration. |
| `CASE_STUDY_PROOF_DIR` | No | The test runner receives no override for this check. |
| `CATALOGUE_DIR` | No | The check uses its built-in test configuration. |
| `CHROME_PATH` | No | The test runner receives no override for this check. |
| `CHROMIUM_EXECUTABLE` | No | The check uses its built-in test configuration. |
| `CHROMIUM_PATH` | No | The check uses its built-in test configuration. |
| `CLI_W4_COMMAND_TRANSCRIPT` | No | The test runner receives no override for this check. |
| `CLI_W4_TRANSCRIPT` | No | The test runner receives no override for this check. |
| `CODEX_PROXY_CERT` | No | The check uses its built-in test configuration. |
| `CODE_PROOF_PYTHON` | No | The test runner receives no override for this check. |
| `COMMAND_ACCEPTANCE_CLIENTS` | No | The test runner receives no override for this check. |
| `COMMAND_BROWSER` | No | The check uses its built-in test configuration. |
| `COMMAND_REPO_SNAPSHOT` | No | The check uses its built-in test configuration. |
| `COMMAND_STREAMING_MODE` | No | The test runner receives no override for this check. |
| `COMMAND_STREAMING_THREAD` | No | The test runner receives no override for this check. |
| `COMMAND_TEST_OUTPUT` | No | The check uses its built-in test configuration. |
| `COMMAND_TEST_TOOLS` | No | The check uses its built-in test configuration. |
| `CORE1_CHROMIUM` | No | The test runner receives no override for this check. |
| `CORE1_ESBUILD_PATH` | No | The check uses its built-in test configuration. |
| `CORE1_PLAYWRIGHT_PATH` | No | The check uses its built-in test configuration. |
| `CORE1_SCREENSHOT_DIR` | No | The check uses its built-in test configuration. |
| `CORE2_CHROMIUM` | No | The test runner receives no override for this check. |
| `CORE2_ESBUILD_PATH` | No | The check uses its built-in test configuration. |
| `CORE2_PLAYWRIGHT_PATH` | No | The check uses its built-in test configuration. |
| `CORE2_SCREENSHOT_DIR` | No | The check uses its built-in test configuration. |
| `CRM_ASSEMBLED_ROOT` | No | The test harness must supply this before the affected check can run. |
| `DASHBOARD_TEST_OUTPUT` | No | The check uses its built-in test configuration. |
| `DASH_CHROMIUM` | No | The check uses its built-in test configuration. |
| `ESBUILD` | No | The check uses its built-in test configuration. |
| `ESBUILD_MODULE` | No | The test runner receives no override for this check. |
| `F06_CHROMIUM` | No | The test runner receives no override for this check. |
| `F06_DEBUG` | No | The test runner receives no override for this check. |
| `F06_ESBUILD_PATH` | No | The check uses its built-in test configuration. |
| `F06_PLAYWRIGHT_PATH` | No | The check uses its built-in test configuration. |
| `F06_SCREENSHOT_DIR` | No | The check uses its built-in test configuration. |
| `FONT_PROOF_OUTPUT` | No | The check uses its built-in test configuration. |
| `GATE2_POSTGRES_SOCKET` | No | The test runner receives no override for this check. |
| `GITHUB_ACTIONS` | No | The test runner receives no override for this check. |
| `HF_HUB_OFFLINE` | No | The test harness must supply this before the affected check can run. |
| `HOMEPAGE_URL` | No | The check uses its built-in test configuration. |
| `J4_TEST_POSTGRES_PORT` | No | The test runner receives no override for this check. |
| `LANGFUSE_TEST_URL` | No | The test harness must supply this before the affected check can run. |
| `LITELLM_LOCAL_MODEL_COST_MAP` | No | The test runner receives no override for this check. |
| `MARKET_DOCS_PROOF_BUCKET` | No | The test harness must supply this before the affected check can run. |
| `MARKET_LAB_H7_SCREENSHOTS` | No | The check uses its built-in test configuration. |
| `MEMORY_PROOF_PATH` | No | The test runner receives no override for this check. |
| `MOA_CHROMIUM_PACKAGE` | No | The test runner receives no override for this check. |
| `MOA_ESBUILD_PATH` | No | The check uses its built-in test configuration. |
| `MOA_PLAYWRIGHT_PATH` | No | The check uses its built-in test configuration. |
| `MOA_SCREENSHOT_DIR` | No | The check uses its built-in test configuration. |
| `MOBILE_TEST_DATABASE_URL` | Yes | The test runner receives no override for this check. |
| `MOOT_LOCAL_CHROMIUM` | No | The test runner receives no override for this check. |
| `MOOT_LOCAL_CONFIG` | No | The test harness must supply this before the affected check can run. |
| `MOOT_LOCAL_LIVEKIT_URL` | No | The check uses its built-in test configuration. |
| `MOOT_LOCAL_TLS_CA_FILE` | No | The test harness must supply this before the affected check can run. |
| `MOOT_SCREENSHOT_DIR` | No | The check uses its built-in test configuration. |
| `MOOT_TEST_DATABASE_URL` | Yes | The test runner receives no override for this check. |
| `NAV_CHROMIUM` | No | The check uses its built-in test configuration. |
| `NAV_ESBUILD_PATH` | No | The check uses its built-in test configuration. |
| `NAV_PLAYWRIGHT_PATH` | No | The check uses its built-in test configuration. |
| `NAV_SCREENSHOT_DIR` | No | The check uses its built-in test configuration. |
| `PAID_STEPS_TEST_DATABASE_URL` | Yes | The test runner receives no override for this check. |
| `PAID_STEP_TYPESCRIPT` | No | The test runner receives no override for this check. |
| `PLACEHOLDER_MCP_SECRET` | Yes | The check uses its built-in test configuration. |
| `PLAYWRIGHT_CHROMIUM_EXECUTABLE` | No | The check uses its built-in test configuration. |
| `PLAYWRIGHT_MODULE` | No | The check uses its built-in test configuration. |
| `POOL_SCHEMA_DATABASE_URL` | Yes | The test harness must supply this before the affected check can run. |
| `PYTHON` | No | The check uses its built-in test configuration. |
| `RADIX_BROWSER_MODULES` | No | The check uses its built-in test configuration. |
| `RADIX_I8_TEST_DATABASE_URL` | Yes | The test harness must supply this before the affected check can run. |
| `RADIX_OSV_REAL` | No | The test harness must supply this before the affected check can run. |
| `RADIX_PASSIVE_TEST_DATABASE_URL` | Yes | The test harness must supply this before the affected check can run. |
| `READ1_CHROMIUM_EXECUTABLE` | No | The check uses its built-in test configuration. |
| `RECORD_PAGES_DATA` | No | The test harness must supply this before the affected check can run. |
| `RECORD_PAGES_VIEW` | No | The test harness must supply this before the affected check can run. |
| `RESTORE_DRILL_E2E` | No | The test runner receives no override for this check. |
| `RESTORE_DRILL_PG` | No | The check uses its built-in test configuration. |
| `RESTORE_TARGET_RUN` | No | The check uses its built-in test configuration. |
| `RIG2_CONTAINER_IMAGES` | No | The test runner receives no override for this check. |
| `RIG2_DOCKER` | No | The check uses its built-in test configuration. |
| `RIG2_HERMES_IMAGE` | No | The test harness must supply this before the affected check can run. |
| `RIG_3D_TEST_DATABASE_URL` | Yes | The test harness must supply this before the affected check can run. |
| `RIG_3D_TEST_DATA_DIR` | No | The test harness must supply this before the affected check can run. |
| `RIG_3D_WIDGET_DIR` | No | The check uses its built-in test configuration. |
| `RIG_API_URL` | No | The check uses its built-in test configuration. |
| `RIG_CN_EXPORT` | No | The test runner receives no override for this check. |
| `RIG_DELETE_PROOF_DATABASE_URL` | Yes | The test harness must supply this before the affected check can run. |
| `RIG_ESBUILD_PATH` | No | The check uses its built-in test configuration. |
| `RIG_FORGE_CONTAINER_IMAGE` | No | The test runner receives no override for this check. |
| `RIG_L1_GOLDEN_OUTPUT` | No | The test harness must supply this before the affected check can run. |
| `RIG_PLAYWRIGHT_PATH` | No | The check uses its built-in test configuration. |
| `RIG_PROOF_DIR` | No | The check uses its built-in test configuration. |
| `RIG_SAMPLE_ORIGIN` | No | The check uses its built-in test configuration. |
| `RIG_SCREENSHOT_DIR` | No | The test harness must supply this before the affected check can run. |
| `RIG_TANK_URL` | No | The check uses its built-in test configuration. |
| `RIG_TRAEFIK_TEST_BINARY` | No | The test harness must supply this before the affected check can run. |
| `RLS_TEST_DATABASE_URL` | Yes | The test runner receives no override for this check. |
| `ROUTELLM_PROOF_OUTPUT` | No | The test runner receives no override for this check. |
| `RX5_SCHEMA_DATABASE_URL` | Yes | The test runner receives no override for this check. |
| `SCREENSHOT_DIR` | No | The check uses its built-in test configuration. |
| `SHELL_SHOTS` | No | The test runner receives no override for this check. |
| `SKALA_AXE_PATH` | No | The test runner receives no override for this check. |
| `SKALA_B3_PROOF_DIR` | No | The check uses its built-in test configuration. |
| `SKALA_B3_TEST_DATABASE_URL` | Yes | The test runner receives no override for this check. |
| `SKALA_BRAIN_ENABLED` | No | Skala's brain (skala-brain on the servers, Tank's /v1/skala/brain corridor) stays off: no skill drafts or improvements. Tank and the brain both read it. |
| `SKALA_CHROMIUM_PATH` | No | The check uses its built-in test configuration. |
| `SKALA_ESBUILD_PATH` | No | The check uses its built-in test configuration. |
| `SKALA_INTAKE_PROOF_DIR` | No | The test runner receives no override for this check. |
| `SKALA_INTAKE_TEST_DATABASE_URL` | Yes | The test harness must supply this before the affected check can run. |
| `SKALA_PLAYWRIGHT_PATH` | No | The check uses its built-in test configuration. |
| `SKALA_SHOTS_DIR` | No | The check uses its built-in test configuration. |
| `SQUAD_ONLY` | No | The test runner receives no override for this check. |
| `SQUAD_SHOTS` | No | The test runner receives no override for this check. |
| `TANK_BOOT_DATABASE_URL` | Yes | The check uses its built-in test configuration. |
| `TANK_GATE78_CORE_REPO` | No | The test runner receives no override for this check. |
| `TANK_SOURCE_DIR` | No | The test harness must supply this before the affected check can run. |
| `TANK_SOURCE_REPO` | No | The test harness must supply this before the affected check can run. |
| `TENANT_BUS_REDIS_URL` | Yes | The test runner receives no override for this check. |
| `TERVORY_PLACEHOLDER_PRIVATE` | No | The child-process isolation proof expects the private fixture input to be absent. |
| `TERVORY_TEST_OUTBOUND_MARKER` | No | The test runner receives no override for this check. |
| `TERVORY_TEST_RELEASE_BASE` | No | The test runner receives no override for this check. |
| `TERVORY_TEST_RELEASE_ORIGIN` | No | The test runner receives no override for this check. |
| `TEST_ALLOWED` | No | The test harness must supply this before the affected check can run. |
| `TEST_BIND` | No | The test harness must supply this before the affected check can run. |
| `TEST_COMMAND` | No | The test harness must supply this before the affected check can run. |
| `TEST_UPSTREAM` | Yes | The test harness must supply this before the affected check can run. |
| `TG3_COMPOSE_BINARY` | No | The test runner receives no override for this check. |
| `TIGER_ACCEPTANCE_ROW` | No | The test runner receives no override for this check. |
| `TIGER_JOURNEY_API` | No | The test runner receives no override for this check. |
| `TIGER_JOURNEY_TENANT` | No | The test runner receives no override for this check. |
| `TIGER_MAIL_EVIDENCE_DIR` | No | The test harness must supply this before the affected check can run. |
| `TIGER_MAIL_TEST_DATABASE_URL` | Yes | The test runner receives no override for this check. |
| `TIGER_NAME_PROOF_DIR` | No | The check uses its built-in test configuration. |
| `TIGER_PROJECT_ROOT` | No | The test harness must supply this before the affected check can run. |
| `TIGER_PROOF_DIR` | No | The check uses its built-in test configuration. |
| `TIGER_TEST_TOOLS` | No | The check uses its built-in test configuration. |
| `TISAN_ACCEPTANCE_ROW` | No | The test runner receives no override for this check. |
| `TISAN_CHECK_CORE` | No | The test runner receives no override for this check. |
| `TISAN_QUALITY_PROOF` | No | The test runner receives no override for this check. |
| `TISAN_RUN_BUILD` | No | The test runner receives no override for this check. |
| `TISAN_RUN_QUALITY_BUILD` | No | The test runner receives no override for this check. |
| `TISAN_TEST_CHECKER` | No | The check uses its built-in test configuration. |
| `TISAN_TEST_PLAYWRIGHT` | No | The check uses its built-in test configuration. |
| `TISAN_TRIGGER_ROUTES` | No | The check uses its built-in test configuration. |
| `TRAIN1_ESBUILD_PATH` | No | The check uses its built-in test configuration. |
| `TRAIN1_PLAYWRIGHT_PATH` | No | The check uses its built-in test configuration. |
| `TRAIN1_SCREENSHOT_DIR` | No | The check uses its built-in test configuration. |
| `TRAINING_SCHEMA_DATABASE_URL` | Yes | The test runner receives no override for this check. |
| `TRIGGER_BROWSER_TOOLS` | No | The check uses its built-in test configuration. |
| `TRIGGER_INTERNAL_CHECKER_TEST` | No | The test runner receives no override for this check. |
| `TRIGGER_LAUNCH_EVIDENCE_DIR` | No | The test runner receives no override for this check. |
| `TRIGGER_REPORT_EVIDENCE` | No | The test runner receives no override for this check. |
| `TRIGGER_SECOND_EVIDENCE` | No | The test runner receives no override for this check. |
| `TYPESCRIPT_PATH` | No | The check uses its built-in test configuration. |
| `W4_BASELINE` | No | The test runner receives no override for this check. |
| `W4_FIXTURES` | No | The check uses its built-in test configuration. |
| `W4_OUTPUT` | No | The check uses its built-in test configuration. |
| `W4_ROUTES` | No | The check uses its built-in test configuration. |
| `W4_SCREEN` | No | The check uses its built-in test configuration. |
| `W4_SCREENSHOTS` | No | The check uses its built-in test configuration. |
| `WEBSITE_ROUTES` | No | The check uses its built-in test configuration. |
| `WORKSPACE_BROWSER_BACKEND` | No | The test runner receives no override for this check. |
| `WORKSPACE_BROWSER_HEADERS` | Yes | The test runner receives no override for this check. |
| `WORKSPACE_BROWSER_OUTPUT` | No | The test runner receives no override for this check. |
| `WORKSPACE_BROWSER_TENANT` | No | The test runner receives no override for this check. |
| `WORKSPACE_BROWSER_TOOLS` | No | The check uses its built-in test configuration. |
| `WORKSPACE_BROWSER_USER` | No | The test runner receives no override for this check. |
| `ZENAS_ALERT_EVIDENCE_DIR` | No | The test harness must supply this before the affected check can run. |
| `ZENAS_PROOF_TENANT_ID` | No | The test harness must supply this before the affected check can run. |
| `ZENAS_PROOF_USER_ID` | No | The test harness must supply this before the affected check can run. |
| `ZENAS_SCHEMA_DATABASE_URL` | Yes | The check uses its built-in test configuration. |

### Tiger

| Name | Secret | When unset |
| --- | --- | --- |
| `TIGER_AGENT_URL` | No | The consumer receives no configured setting. |
| `TIGER_BRAIN_URL` | No | Uses the consumer’s built-in fallback. |
| `TIGER_DATASET_REVISION` | No | The consumer receives no configured setting. |
| `TIGER_MAX_PAGES` | No | Compose supplies the service default. |
| `TIGER_SMTP_PORT` | No | Uses the mailer’s default port. |
| `TIGER_URL` | No | Uses the consumer’s built-in fallback. |

### Tisan

| Name | Secret | When unset |
| --- | --- | --- |
| `DATA_DIR` | No | Uses the consumer’s built-in fallback. |
| `PLAYWRIGHT_BROWSERS_PATH` | No | A direct lookup fails if execution reaches it without the setting. |
| `TISAN_AGENT_URL` | No | The consumer receives no configured setting. |
| `TISAN_BRAIN_URL` | No | Uses the consumer’s built-in fallback. |
| `TISAN_CHECK_CHROME_PORT` | No | The Node consumer receives no override. |
| `TISAN_CHECK_ORIGIN` | No | Uses the consumer’s built-in fallback. |
| `TISAN_CHECK_PAGES` | No | The Node consumer receives no override. |
| `TISAN_CHECK_PROXY` | No | The Node consumer receives no override. |
| `TISAN_CONTACT_TRUST_PROXY` | No | Contact-form rate limits treat every visitor as one source. Set to 1 only behind an ingress that overwrites X-Real-IP. |
| `TISAN_FIGMA` | No | Uses the consumer’s built-in fallback. |
| `TISAN_FIGMA_FIXTURE` | No | Uses the consumer’s built-in fallback. |
| `TISAN_NPM_CACHE` | No | Uses the consumer’s built-in fallback. |
| `TISAN_NPM_OFFLINE` | No | Uses the consumer’s built-in fallback. |
| `TISAN_SCAFFOLD` | No | Uses the consumer’s built-in fallback. |
| `TISAN_TEMPLATE` | No | Uses the consumer’s built-in fallback. |
| `TISAN_URL` | No | The consumer receives no configured setting. |

### Training and GPU jobs

| Name | Secret | When unset |
| --- | --- | --- |
| `GOLD_AUTO_MAX` | No | Uses the consumer’s built-in fallback. |
| `HF_JOBS_PYTHON` | No | The consumer tries its next configured alternative. |
| `HF_TRAIN_BASE_MODEL` | No | Tervor Code uses the founder pin, Qwen/Qwen3.8-27B (an unapproved base is refused); Lite training reports not_configured. |
| `HF_TRAIN_BASE_REVISION` | No | Tervor Code uses the pinned Hub commit; Lite training reports not_configured. |
| `HF_TRAIN_MAX_USD` | No | Uses the consumer’s built-in fallback. |
| `OUTPUT_REPO` | No | Uses the consumer’s built-in fallback. |
| `TRAIN_AGENT` | No | Uses the consumer’s built-in fallback. |
| `TRAIN_DAY` | No | Uses the consumer’s built-in fallback. |
| `TRANSFORMERS_OFFLINE` | No | Nothing to fill in: Tank's image sets it to 1 beside `HF_HUB_OFFLINE`. Unset, the training launcher starts online without a fresh process. |

### Trigger

| Name | Secret | When unset |
| --- | --- | --- |
| `META_APP_ID` | No | Compose passes an empty setting to the service. |
| `META_APP_REVIEW_APPROVED` | No | Compose passes an empty setting to the service. |
| `META_GRAPH_VERSION` | No | Compose passes an empty setting to the service. |
| `META_IG_BUSINESS_ID` | No | Compose passes an empty setting to the service. |
| `TRIGGER_AGENT_URL` | No | The consumer receives no configured setting. |
| `TRIGGER_BOT_TRUSTED_PROXY_CIDRS` | No | The bot disregards forwarded client IP headers from untrusted proxies. |
| `TRIGGER_RECALL_TOKEN_BUDGET` | No | Uses the consumer’s built-in fallback. |
| `TRIGGER_URL` | No | The consumer receives no configured setting. |

### Trigger CRM

| Name | Secret | When unset |
| --- | --- | --- |
| `ADMIN_EMAIL` | No | Compose supplies the service default. |
| `ALLOWED_HOSTS` | No | Compose supplies the service default. |
| `BODY_SIZE_LIMIT` | No | Compose supplies the service default. |
| `CELERY_BROKER_URL` | Yes | The consuming database or broker client lacks this connection override. |
| `CELERY_RESULT_BACKEND` | Yes | The consuming database or broker client lacks this connection override. |
| `CORS_ALLOWED_ORIGINS` | No | Compose supplies the service default. |
| `CORS_ALLOW_ALL` | No | Compose supplies the service default. |
| `CSRF_TRUSTED_ORIGINS` | No | Compose supplies the service default. |
| `DBHOST` | No | Compose passes an empty setting to the service. |
| `DBNAME` | No | Compose supplies the service default. |
| `DBPORT` | No | Compose supplies the service default. |
| `DBUSER` | No | Compose supplies the service default. |
| `DEBUG` | No | Compose supplies the service default. |
| `DEFAULT_FROM_EMAIL` | No | Compose supplies the service default. |
| `DJANGO_SETTINGS_MODULE` | No | The consumer receives no configured setting. |
| `DOMAIN_NAME` | No | Compose supplies the service default. |
| `EMAIL_BACKEND` | No | Compose supplies the service default. |
| `EMAIL_HOST` | No | Compose supplies the service default. |
| `EMAIL_HOST_USER` | No | Compose supplies the service default. |
| `EMAIL_PORT` | No | Compose supplies the service default. |
| `EMAIL_TIMEOUT` | No | Compose supplies the service default. |
| `EMAIL_USE_SSL` | No | Compose supplies the service default. |
| `EMAIL_USE_TLS` | No | Compose supplies the service default. |
| `FRONTEND_URL` | No | Compose supplies the service default. |
| `PUBLIC_DJANGO_API_URL` | No | Compose supplies the service default. |
| `TRUST_PROXY_SSL_HEADER` | No | Compose supplies the service default. |

### Trigger sign-in

| Name | Secret | When unset |
| --- | --- | --- |
| `TERVORY_ADMIN_USER_IDS` | No | Supplied by Trigger sign-in setup. |
| `TRIGGER_SIGNIN_ADMIN_DISPLAY_NAME` | No | Uses the sign-in service’s built-in setup behavior. |
| `TRIGGER_SIGNIN_CLIENT_ID` | No | Supplied by Trigger sign-in setup. |
| `TRIGGER_CUSTOMER_ADMIN_DISPLAY_NAME` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_CRM_ENABLED` | No | Enables the customer contact endpoint only in the CRM connector. |
| `TRIGGER_CUSTOMER_ADMIN_EMAIL` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_ADMIN_TEMP_PASSWORD` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_BACKUP_ACCESS_ID` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_BACKUP_ACCESS_SECRET` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_BACKUP_ACCOUNT` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_BACKUP_BUCKET` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_BACKUP_IMAGE` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_BACKUP_RECIPIENT` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_BOOTSTRAP_KEY_EXPIRATION` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_DB_PASSWORD` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_EDGE_NETWORK` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_LOGIN_CLIENT_PAT_EXPIRATION` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_MACHINE_TOKEN` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_MASTERKEY` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_LOKD_ORIGINS` | No | Exact production and test HTTPS origins for this client. |
| `TRIGGER_CUSTOMER_TNGO_TV_ORIGINS` | No | Exact production and test HTTPS origins for this client. |
| `TRIGGER_CUSTOMER_CUSTOM_NATION_ORIGINS` | No | Exact production and test HTTPS origins for this client. |
| `TRIGGER_CUSTOMER_AMMOSYNC_ORIGINS` | No | Exact production and test HTTPS origins for this client. |
| `TRIGGER_CUSTOMER_ORGANISATIONS` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_POSTGRES_ADMIN_PASSWORD` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_SESSION_COOKIE_SECRET` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_SETUP_IMAGE` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_SMTP_FROM` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_SMTP_FROM_NAME` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_SMTP_HOST` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_SMTP_PASSWORD` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_SMTP_PORT` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_SMTP_USER` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_WIDGET_CLIENTS` | No | Only used by customer sign-in when configured. |
| `TRIGGER_CUSTOMER_WIDGET_WORDING` | No | Only used by customer sign-in when configured. |
| `TRIGGER_SIGNIN_ISSUER` | No | Supplied by Trigger sign-in setup. |
| `TRIGGER_SIGNIN_ORG_TENANTS` | No | Supplied by Trigger sign-in setup. |
| `TRIGGER_SIGNIN_PROJECT_ID` | No | Supplied by Trigger sign-in setup. |
| `TRIGGER_SIGNIN_REVIEWERS` | No | Uses the sign-in service’s built-in setup behavior. |
| `TRIGGER_SIGNIN_SMTP_FROM` | No | Compose supplies the sign-in mail default. Override only when using a different transport or sender. |
| `TRIGGER_SIGNIN_SMTP_FROM_NAME` | No | Compose supplies the sign-in mail default. Override only when using a different transport or sender. |
| `TRIGGER_SIGNIN_SMTP_HOST` | No | Compose supplies the sign-in mail default. Override only when using a different transport or sender. |
| `TRIGGER_SIGNIN_SMTP_PORT` | No | Compose supplies the sign-in mail default. Override only when using a different transport or sender. |
| `TRIGGER_SIGNIN_SMTP_USER` | No | Compose supplies the sign-in mail default. Override only when using a different transport or sender. |
| `TRIGGER_SIGNIN_WORKSPACE_CLIENT_ID` | No | Supplied by Trigger sign-in setup. |

### Servers (Hetzner, server-release)

| Name | Secret | When unset |
| --- | --- | --- |
| `CLOUDFLARE_TUNNEL_TOKEN` | Yes | Set by the release for each server from the Cloudflare API; never set by hand. Compose refuses to start cloudflared without it. |
| `EGRESS_BURST` | No | Compose supplies the service default (10). |
| `EGRESS_IDLE_SECONDS` | No | Uses the consumer’s built-in fallback (60). |
| `EGRESS_MAX_PER_HOST` | No | Compose supplies the service default (6). |
| `EGRESS_MAX_SECONDS` | No | Uses the consumer’s built-in fallback (300). |
| `EGRESS_MAX_TUNNELS` | No | Compose supplies the service default (64). |
| `EGRESS_PORT` | No | Uses the consumer’s built-in fallback (3128). |
| `EGRESS_RATE_PER_MIN` | No | Compose supplies the service default (60 per site per minute). |
| `IMAGE_PRODUCT_BASE` | No | Set by the release: Base's room image from tervory-base, the commit and digest in ops/servers/products-lock.json; never set by hand. Compose refuses to start the service without it. |
| `IMAGE_PRODUCT_BASE_BRAIN` | No | Set by the release (signed image by commit and digest); never set by hand. Compose refuses to start the service without it. |
| `IMAGE_PRODUCT_BASE_BROWSER` | No | Set by the release (signed image by commit and digest); never set by hand. Compose refuses to start the service without it. |
| `IMAGE_PRODUCT_BASE_BROWSER_GATEWAY` | No | Set by the release (signed image by commit and digest); never set by hand. Compose refuses to start the service without it. |
| `IMAGE_PRODUCT_BASE_SANDBOX` | No | Set by the release (signed image by commit and digest); never set by hand. Compose refuses to start the service without it. |
| `IMAGE_ALLOY` | No | Set by the release (grafana/alloy at the version in ops/servers/monitoring/alloy-version, by digest); never set by hand. Compose refuses to start Alloy without it. |
| `IMAGE_CLOUDFLARED` | No | Set by the release (signed image by commit and digest); never set by hand. Compose refuses to start the service without it. |
| `IMAGE_PRODUCT_AUTUMBRA_ROOM` | No | The release sets this from the product commit and digest in products-lock.json. |
| `IMAGE_PRODUCT_AUTUMBRA_BROWSER` | No | The release sets this from the product commit and digest in products-lock.json. |
| `IMAGE_MAIN_AGENT_ROLES` | No | Set by the release (signed image by commit and digest); never set by hand. Compose refuses to start the service without it. |
| `IMAGE_MAIN_FERRY` | No | Set by the release (signed image by commit and digest); never set by hand. Compose refuses to start the service without it. |
| `IMAGE_MAIN_HERMES` | No | Set by the release (signed image by commit and digest); never set by hand. Compose refuses to start the service without it. |
| `IMAGE_MAIN_LITELLM` | No | Set by the release (signed image by commit and digest); never set by hand. Compose refuses to start the service without it. |
| `IMAGE_MAIN_LOCAL_MODEL` | No | Set by the release (signed image by commit and digest); never set by hand. Compose refuses to start the service without it. |
| `IMAGE_MAIN_LOCAL_MODEL_LARGE` | No | Set by the release (signed image by commit and digest); never set by hand. Compose refuses to start the service without it. |
| `IMAGE_PRODUCT_MARKET_LAB_RESEARCHER` | No | Set by the release (signed image by commit and digest); never set by hand. Compose refuses to start the service without it. |
| `IMAGE_MAIN_MCP` | No | Set by the release (signed image by commit and digest); never set by hand. Compose refuses to start the service without it. |
| `IMAGE_MAIN_SEARXNG` | No | Set by the release (signed image by commit and digest); never set by hand. Compose refuses to start the service without it. |
| `IMAGE_MAIN_TANK` | No | Set by the release (signed image by commit and digest); never set by hand. Compose refuses to start the service without it. |
| `IMAGE_PRODUCT_MARKET_LAB` | No | Set by the release (signed image by commit and digest); never set by hand. Compose refuses to start the service without it. |
| `IMAGE_PRODUCT_RADIX` | No | Set by the release: Radix's image from tervory-radix (agent-radix, radix-egress-proxy and passive-egress), the commit and digest in ops/servers/products-lock.json; never set by hand. Compose refuses to start the services without it. |
| `IMAGE_PRODUCT_TIGER` | No | Set by the release: Tiger's browser image (ghcr.io/tervory-ai/tiger, built in tervory-tiger) at the commit and digest ops/servers/products-lock.json records; never set by hand. Compose refuses to start the service without it. |
| `IMAGE_PRODUCT_RIG` | No | Set by the release: Rig's room image (ghcr.io/tervory-ai/rig, built in tervory-rig) at the commit and digest ops/servers/products-lock.json records; never set by hand. Compose refuses to start the service without it. |
| `IMAGE_PRODUCT_RIG_BRAIN` | No | Set by the release: Rig's brain image (ghcr.io/tervory-ai/rig-brain, built in tervory-rig) at the commit and digest ops/servers/products-lock.json records; never set by hand. Compose refuses to start the service without it. |
| `IMAGE_PRODUCT_SKALA_BRAIN` | No | Set by the release: Skala's brain image (ghcr.io/tervory-ai/skala-brain, built in tervory-skala) at the commit and digest ops/servers/products-lock.json records; never set by hand. Compose refuses to start the service without it. |
| `IMAGE_PRODUCT_RIG_FORGE` | No | Set by the release: Rig's Forge image (ghcr.io/tervory-ai/rig-forge, built in tervory-rig; rig-forge and rig-forge-egress run it) at the commit and digest ops/servers/products-lock.json records; never set by hand. Compose refuses to start the service without it. |
| `IMAGE_PRODUCT_TISAN` | No | Set by the release: Tisan's image from tervory-tisan, the commit and digest in ops/servers/products-lock.json; never set by hand. Compose refuses to start the service without it. |
| `IMAGE_PRODUCT_TRIGGER` | No | Set by the release: the Trigger (CRM) room image (ghcr.io/tervory-ai/trigger, built in tervory-trigger) at the commit and digest ops/servers/products-lock.json records; never set by hand. Compose refuses to start the service without it. |
| `IMAGE_PRODUCT_WORKSPACE` | No | Set by the release: the Workspace's image (ghcr.io/tervory-ai/workspace, built in tervory-workspace) at the commit and digest ops/servers/products-lock.json records; never set by hand. Compose refuses to start the service without it. |
| `IMAGE_PRODUCT_ZENAS` | No | Set by the release (Zenas's image from Tervory-AI/tervory-zenas, by the commit and digest in ops/servers/products-lock.json); never set by hand. Compose refuses to start the service without it. |
| `IMAGE_SERVERS_EDGE` | No | Set by the release (signed image by commit and digest); never set by hand. Compose refuses to start the service without it. |
| `IMAGE_SERVERS_DB` | No | Set by the release: the servers' own Postgres image (ops/servers/db) by commit and digest; never set by hand. Compose refuses to start the database without it. |
| `DB_BACKUP_PASSPHRASE` | Yes | Set by the release, derived from BACKUP_AGE_KEY; never set by hand. Encrypts the database's backups in R2. Compose refuses to start the database without it. |
| `TRIGGER_SIGNIN_SYSTEM_KEY_DATA` | Yes | Set by the release, derived from TRIGGER_SIGNIN_MASTERKEY (ops/servers/signin_system_key.py); never set by hand. The public half of the sign-in's ops key (system user tervory-ops), which the signin-setup workflow signs with. Compose refuses to start the sign-in without it. |
| `SMTP_TOKEN_SEALED` | No | Never a stored setting: the signin-setup workflow's input, a Cloudflare Email Sending token sealed (RSA-OAEP) to the sign-in's ops key, so it never shows in a log. apply makes it the sign-in's email sender password. |
| `SIGNUP_PEOPLE` | No | Never a stored setting: signin-setup's signup input ("First Last email;..."), signed up through app.tervory.com/sign-up as a visitor would. |
| `WORKER_TOKEN_SEALED` | No | Never a stored setting: the workspace-edge-settings workflow's input, a Workers-only Cloudflare token sealed (RSA-OAEP) to the sign-in's ops key. Used instead of the production CLOUDFLARE_API_TOKEN, which may not edit the Workspace Worker's settings. |
| `TEST_EMAILS` | No | Never a stored setting: signin-setup's testlogin input, which @tervory.com test tenant admins get a derived password and a verified email. |
| `WALKTHROUGH_PEOPLE` | No | Never a stored setting: client-walkthrough's input ("email=product,...;"), Tervory's own test tenants only. |
| `WALKTHROUGH_PASSWORDS` | No | Never a stored setting: the walkthrough's derived test passwords (from TRIGGER_SIGNIN_MASTERKEY), masked in the log. |
| `TRIGGER_SIGNIN_TANK_KEY_DATA` | Yes | Set by the release, derived from TRIGGER_SIGNIN_MASTERKEY; never set by hand. The public half of Tank's own sign-in user (tervory-tank: IAM and org owner, no system role). |
| `CLIENT_SIGNON_PROVISION_KEY` | No | Set by the release, derived from TRIGGER_SIGNIN_MASTERKEY: tervory-tank's private half, which Tank signs its sign-in calls with (sign-up, invites, reading its resource IDs at start). A CLIENT_SIGNON_PROVISION_TOKEN, if set, is used instead. TANK_WORKSPACE_ASSERTION_KEY, CLIENT_SIGNON_RATE_KEY and CLIENT_SIGNON_INGRESS_KEY are derived the same way when unset. |
| `TRIGGER_SIGNIN_REMOTE_DIRECTORY` | No | `off` in the slim layout (set by the release): no ZA Tank, so the sign-in reads no regional tenant directory. Default `on`. |
| `IMAGE_PRODUCT_TIGER_ROOM` | No | The release sets this from the product commit and digest in products-lock.json. |
| `RELEASE_ID` | No | Set by the release; never set by hand. Tank's /health reports it, so a deploy waits for that exact release (two releases of one commit differ only by their engine switches). |
| `RELEASE_SHA` | No | Set by the release; never set by hand. Compose refuses to start Tank without it. |
| `SERVER_ROLE` | No | Set by the updater on each server (a or b, from bootstrap); never set by hand. Compose refuses to start Alloy without it. |
| `SERVER_DOMAIN` | No | server-release variable. Uses tervory.com. |
| `SERVER_WAIT_S` | No | Uses the consumer’s built-in fallback (1500 s per server). |
| `STEERING` | No | Set from the server-release variable SERVER_STEERING. Uses off (failover). |
| `TIGER_EGRESS_PROXY` | No | Tiger's browser loads pages directly (Boston); on the new servers Compose sets it. |
| `GPU_ADAPTERS_STATUS_URL` | No | The GPU health service asks http://tervor-adapters:8081/status. |
| `GPU_RELAY_ACCESS_ID` | Yes | Compose sets it from TERVOR_GPU_ACCESS_CLIENT_ID; the relay stops if it is missing. |
| `GPU_RELAY_ACCESS_SECRET` | Yes | Compose sets it from TERVOR_GPU_ACCESS_CLIENT_SECRET; the relay stops if it is missing. |
| `GPU_RELAY_HOST` | No | Compose sets it from TERVOR_GPU_HOST; the relay stops if it is missing. |
| `TERVOR_VLLM_URL` | No | Compose sets it to the vLLM service on the GPU server. |
| `VLLM_API_KEY` | Yes | Compose sets it from TERVOR_GPU_API_KEY; vLLM refuses to start without it. |
| `VARS_JSON` | No | Set by server-release from its variables; never set by hand. |

### Workers

| Name | Secret | When unset |
| --- | --- | --- |
| `GITHUB_APP_PRIVATE_KEY_FILE` | No | The worker tries its private key setting, then its provisioned key file. |
| `GITHUB_TOKEN_FILE` | No | Uses the consumer’s built-in fallback. |
| `WORKER_BRANCH` | No | A direct lookup fails if execution reaches it without the setting. |
| `WORKER_BRIEF` | No | A direct lookup fails if execution reaches it without the setting. |
| `WORKER_CODE_DIR` | No | The consumer receives no configured setting. |
| `WORKER_DNS` | No | Uses the consumer’s built-in fallback. |
| `WORKER_ISSUE` | No | A direct lookup fails if execution reaches it without the setting. |
| `WORKER_LINK` | No | Uses the consumer’s built-in fallback. |
| `WORKER_MAX_TASKS` | No | The consumer receives no configured setting. |
| `WORKER_POLL_SECONDS` | No | The consumer receives no configured setting. |
| `WORKER_PORT` | No | The consumer receives no configured setting. |
| `WORKER_PROXY_PORT` | No | Uses the consumer’s built-in fallback. |
| `WORKER_REPO` | No | A direct lookup fails if execution reaches it without the setting. |
| `WORKER_SRV_DIR` | No | Uses the consumer’s built-in fallback. |
| `WORKER_STATE_DIR` | No | The consumer receives no configured setting. |
| `WORKER_TASK_CPUS` | No | The consumer receives no configured setting. |
| `WORKER_TASK_MEMORY` | No | The consumer receives no configured setting. |
| `WORKER_TASK_TIMEOUT_MINUTES` | No | The consumer receives no configured setting. |
| `WORKER_TASK_TYPE` | No | The consumer receives no configured setting. |
| `WORKER_TENANT_ID` | No | A direct lookup fails if execution reaches it without the setting. |
| `WORKER_TITLE` | No | The consumer tries its next configured alternative. |
| `WORKER_UPDATE_CACHE` | No | Uses the consumer’s built-in fallback. |

### Workspace

| Name | Secret | When unset |
| --- | --- | --- |
| `RUNNER_TEMP` | No | A direct lookup fails if execution reaches it without the setting. |

### Workspace and regional routing

| Name | Secret | When unset |
| --- | --- | --- |
| `WORKSPACE_AGENT_URL` | No | The consumer receives no configured setting. |
| `WORKSPACE_SUBMISSIONS_DIR` | No | The Node consumer receives no override. |
| `WORKSPACE_URL` | No | The consumer receives no configured setting. |

### Workspace billing

| Name | Secret | When unset |
| --- | --- | --- |
| `BILLING_PUBLIC_ORIGIN` | No | The Node consumer receives no override. |

### Zenas

| Name | Secret | When unset |
| --- | --- | --- |
| `CAC_MIN_INTERVAL` | No | Uses the consumer’s built-in fallback. |
| `CAP_MAX` | No | The consumer tries its next configured alternative. |
| `COMPTRIB_MIN_INTERVAL` | No | Uses the consumer’s built-in fallback. |
| `CONCOURT_MAX_ITEMS` | No | Compose supplies the service default. |
| `CONCOURT_MIN_INTERVAL` | No | Compose supplies the service default. |
| `COURTLISTENER_DAILY_MAX` | No | Uses the consumer’s built-in fallback. |
| `COURTLISTENER_HOURLY_MAX` | No | Uses the consumer’s built-in fallback. |
| `COURTLISTENER_MAX_PAGES` | No | The consumer tries its next configured alternative. |
| `COURTLISTENER_MIN_INTERVAL` | No | Compose supplies the service default. |
| `DELAWARE_MAX_PAGES` | No | The consumer tries its next configured alternative. |
| `ECFR_DATE` | No | Uses the consumer’s built-in fallback. |
| `GOVZA_ACTS_AS_OF` | No | Uses the consumer’s built-in fallback. |
| `GOVZA_ACTS_MAX_FILES` | No | The consumer receives no configured setting. |
| `GOVZA_ACTS_MAX_PAGES` | No | The consumer receives no configured setting. |
| `GOVZA_MAX_NOTICES` | No | Compose supplies the service default. |
| `GOVZA_MIN_INTERVAL` | No | Compose supplies the service default. |
| `GOVZA_REG_MAX_FILES` | No | The consumer receives no configured setting. |
| `GOVZA_REG_MAX_PAGES` | No | The consumer receives no configured setting. |
| `GOVZA_STATUTE_MIN_INTERVAL` | No | Uses the consumer’s built-in fallback. |
| `GOVZA_STATUTE_WEEK_DAYS` | No | The consumer receives no configured setting. |
| `LABOUR_MAX_YEARS` | No | Uses the consumer’s built-in fallback. |
| `LABOUR_MIN_INTERVAL` | No | Uses the consumer’s built-in fallback. |
| `LAND_MAX_YEARS` | No | Uses the consumer’s built-in fallback. |
| `LAND_MIN_INTERVAL` | No | Uses the consumer’s built-in fallback. |
| `OCJ_MIN_INTERVAL` | No | Uses the consumer’s built-in fallback. |
| `POOL_DISK_CAP_BYTES` | No | Compose supplies the service default. |
| `POOL_USE_FIXTURES` | No | The loader uses its normal source selection. |
| `SAFLII_MAX` | No | The consumer tries its next configured alternative. |
| `SAFLII_MIN_INTERVAL` | No | Compose supplies the service default. |
| `SARS_MAX_YEARS` | No | Uses the consumer’s built-in fallback. |
| `SARS_MIN_INTERVAL` | No | Uses the consumer’s built-in fallback. |
| `SCA_MAX_PAGES` | No | Compose supplies the service default. |
| `SCA_MAX_YEARS` | No | Compose supplies the service default. |
| `SCA_MIN_INTERVAL` | No | Uses the consumer’s built-in fallback. |
| `TRIBUNAL_MIN_INTERVAL` | No | Uses the consumer’s built-in fallback. |
| `USCODE_EDITION` | No | Uses the consumer’s built-in fallback. |
| `USCODE_RELEASE` | No | Uses the consumer’s built-in fallback. |
| `ZA_CASE_MAX_DOCS` | No | Compose supplies the service default. |
| `ZA_CASE_MIN_INTERVAL` | No | Compose supplies the service default. |
| `ZENAS_AGENT_URL` | No | Uses the consumer’s built-in fallback. |
| `ZENAS_CL_BULK_MAX` | No | Uses the consumer’s built-in fallback. |
| `ZENAS_CONVERT_MAX` | No | Uses the consumer’s built-in fallback. |
| `ZENAS_CONVERT_PARALLEL` | No | Uses the consumer’s built-in fallback. |
| `ZENAS_LOAD_TIMEOUT` | No | Uses the consumer’s built-in fallback. |
| `ZENAS_MATTER_SHARING` | No | Compose supplies the service default. |
| `ZENAS_REVIEW` | No | Uses the default room review policy. Street Law still requires pre-launch human review. |
| `ZENAS_SELFTEST_TIMEOUT` | No | Uses the consumer’s built-in fallback. |
| `ZENAS_SMTP_PORT` | No | Uses the mailer’s default port. |
| `ZENAS_URL` | No | The consumer receives no configured setting. |
| `ZENAS_ZA_ARCHIVE_MAX` | No | Uses the consumer’s built-in fallback. |

## Regional setup and accounts

Settings reach the servers one way. The `server-release` workflow, in the GitHub `production` environment, reads the repository variables, then the `production` secret `SERVER_SETTINGS` (one `NAME=value` per line), then its own named secrets. It encrypts each server's settings to that server's age key (`SERVER_A_AGE_RECIPIENT`, `SERVER_B_AGE_RECIPIENT`, later `SERVER_GPU_AGE_RECIPIENT`), signs the release, and each server's updater applies it to the services in `ops/servers/docker-compose.production.yml`. `op=release-plan` lists by name every required setting that is still missing. Engine switches come only from `ops/servers/engine-switches.json`.

Organisation-level GitHub secrets and variables are set once in Tervory-AI → Settings → Secrets and variables → Actions and reach every product repo: `GHCR_PULL_TOKEN`, `GHCR_PULL_USER`, `TANK_READ_TOKEN`, `TANK_REVENDOR_TOKEN`. Cloudflare holds the tunnels, load balancers and DNS that `server-release` sets up (`op=cloudflare-plan`, `op=cloudflare-tunnels`, `op=cloudflare-apply`) with `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_ZONE_ID`. The Workspace Worker's own settings belong to its deploy in tervory-workspace.

## A. App settings on servers a and b (in `SERVER_SETTINGS` unless noted)

**Trigger sign-in, the trigger-signin services on the servers (names only):** TRIGGER_SIGNIN_MASTERKEY, TRIGGER_SIGNIN_SESSION_COOKIE_SECRET, TRIGGER_SIGNIN_POSTGRES_ADMIN_PASSWORD, TRIGGER_SIGNIN_DB_PASSWORD, TRIGGER_SIGNIN_ADMIN_EMAIL, TRIGGER_SIGNIN_ADMIN_TEMP_PASSWORD, TRIGGER_SIGNIN_BOOTSTRAP_KEY_EXPIRATION, TRIGGER_SIGNIN_LOGIN_CLIENT_PAT_EXPIRATION, TRIGGER_SIGNIN_MACHINE_TOKEN, TRIGGER_SIGNIN_SETUP_TOKEN, TRIGGER_SIGNIN_CONFIG_TOKEN

**Trigger sign-in, Tank and Workspace (names only):** TRIGGER_SIGNIN_SETUP_TOKEN, TRIGGER_SIGNIN_CONFIG_TOKEN, TRIGGER_SIGNIN_WORKSPACE_SECRET, TRIGGER_SIGNIN_DIRECTORY_TOKEN, TRIGGER_SIGNIN_SESSIONS_KEY

**Trigger sign-in, routing (names only):** TRIGGER_SIGNIN_PROXY_NETWORK

One sign-in service serves every country, at auth.tervory.com on the servers. Setup emails the founder a link to set their own password and, if wanted, a passkey; nobody uses a generated initial password. Setup binds the native subject, never email. Only Tank and setup receive the setup token; Workspace receives the read-only configuration token, not a setup credential. A ZA Tank, when there is one, is a consumer, not a second sign-in server.

**Shared email** (the morning report and default alerts): SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, SMTP_FROM

**Tank morning report**: FOUNDER_REPORT_TO. Optional per-report overrides are FOUNDER_REPORT_SMTP_HOST, FOUNDER_REPORT_SMTP_PORT, FOUNDER_REPORT_SMTP_USER, FOUNDER_REPORT_SMTP_PASSWORD, FOUNDER_REPORT_SMTP_FROM; otherwise the shared SMTP names above are used. Each enabled Tank sends its region's digest at 07:00 America/Los_Angeles. TANK_GITHUB_READ_TOKEN supplies optional read-only Actions deployment history; unavailable or truncated history is labelled, never counted as a clean deployment.

**Workspace tenant home routing**: TANK_URL and TANK_API_KEY name this Workspace's Tank. TANK_REGION is us-east or za. A connection to the other region uses TANK_URL_ZA with TANK_CONTENT_API_KEY_ZA, or TANK_URL_US with TANK_CONTENT_API_KEY_US. The content keys must be that region's full Workspace key; TANK_API_KEY_ZA and TANK_API_KEY_US remain restricted homes/feeds keys and cannot authorize private content. A ZA Workspace also needs the US content connection for the tenant directory. These names already exist in the runtime configuration; this source change does not set or rotate them. The founder assigns a new tenant's home through PUT /api/tenants/<tenant UUID>/home before first use; changing a recorded home requires a separate migration.

**Market Lab** (free keys): FRED_API_KEY, EIA_API_KEY, CENSUS_API_KEY, LEGISCAN_API_KEY, NOAA_TOKEN, USPTO_API_KEY
**Market Lab email:** MARKET_LAB_SMTP_HOST, MARKET_LAB_SMTP_PORT, MARKET_LAB_SMTP_USER, MARKET_LAB_SMTP_PASSWORD, MARKET_LAB_SMTP_FROM, MARKET_LAB_SMTP_ALERT_ADDRESSES

**Base:** BASE_REFERENCE_FILE_URL (optional founder-approved, dated public HTTPS official reference file when the legacy source is blocked).
**Base company-data trial:** CONTEXT_DEV_API_KEY, CONTEXT_DEV_MAX_CREDITS (existing optional trial only; no new account or paid service is required for ordinary Base checks).

**Tiger email:** TIGER_SMTP_HOST, TIGER_SMTP_PORT, TIGER_SMTP_USER, TIGER_SMTP_PASSWORD, TIGER_SMTP_FROM, TIGER_SMTP_ALERT_ADDRESSES (JSON mapping of tenant UUID to its own recipient; no default address).
**Tiger private sources:** TANK_VAULT_KEY (Tank only), ACCESS_BROWSER_KEY_TIGER (Tank and the Tiger browser only). Keep existing values; never rotate them just to run the sheet.
**Tiger check-now for Rig:** RIG_TIGER_CHECK_KEY (the existing dedicated Rig-to-Tiger check credential).

**Zenas US:** CONGRESS_GOV_API_KEY, LEGISCAN_API_KEY (the same key as Market Lab)
**Zenas review (each room):** ZENAS_REVIEW (default off; scope, identifier and citation checks remain on)
**Zenas email:** ZENAS_SMTP_HOST, ZENAS_SMTP_PORT, ZENAS_SMTP_USER, ZENAS_SMTP_PASSWORD, ZENAS_SMTP_FROM, ZENAS_SMTP_ALERT_ADDRESSES

**Trigger CRM:** TRIGGER_CRM_URL, TRIGGER_CRM_PAT_CONNECTOR, TRIGGER_CRM_TENANT_BINDINGS, TRIGGER_CRM_INTAKE_FORMS, TRIGGER_CRM_INTAKE_KEY_CUSTOMNATION
**Trigger Google (Business Profile):** TRIGGER_GOOGLE_OAUTH_CLIENT_ID, TRIGGER_GOOGLE_OAUTH_CLIENT_SECRET
**Trigger Facebook** (#624): TRIGGER_META_APP_ID, TRIGGER_META_APP_SECRET, TRIGGER_META_INSTAGRAM (Instagram through the same Page)
**Trigger LinkedIn and X:** TRIGGER_LINKEDIN_CLIENT_ID, TRIGGER_LINKEDIN_CLIENT_SECRET, TRIGGER_LINKEDIN_PAGES, TRIGGER_X_CLIENT_ID, TRIGGER_X_CLIENT_SECRET

**Trigger TikTok and YouTube:** TRIGGER_TIKTOK_CLIENT_KEY, TRIGGER_TIKTOK_CLIENT_SECRET, TRIGGER_YOUTUBE_CLIENT_ID, TRIGGER_YOUTUBE_CLIENT_SECRET
**Trigger WhatsApp** (#624): TRIGGER_WHATSAPP_APP_SECRET, TRIGGER_WHATSAPP_VERIFY_TOKEN, TRIGGER_WHATSAPP_TOKEN_CONNECTOR, TRIGGER_WHATSAPP_BINDINGS (includes each number's timezone)
**Trigger chat bot:** TRIGGER_BOT_HANDOVER_ADDRESSES, TRIGGER_BOT_TRUSTED_PROXY_CIDRS

**Tisan:** TISAN_SITES_REPO, TISAN_GITHUB_TOKEN, FIGMA_TOKEN, TISAN_FIGMA_FILES. Sites are reviewed on Cloudflare: TISAN_SITES_REPO is Tervory-AI/tervory-client-sites, and TISAN_GITHUB_TOKEN is a fine-grained token for that repository only with Contents, Workflows and Actions read/write. The review deploy uses the org Cloudflare secrets (CLOUDFLARE_API_TOKEN with Workers Scripts and D1 edit, CLOUDFLARE_ACCOUNT_ID), made available to that repository.

**Autumbra (Ghost app):**
- Edge: CLOUDFLARE_API_TOKEN_ENFORCE, AUTUMBRA_EDGE_CREDENTIAL, AUTUMBRA_EDGE_WEBHOOK_SECRET, AUTUMBRA_CLOUDFLARE_WEBHOOK_SECRET
- Google Workspace alerts: AUTUMBRA_GOOGLE_PUSH_AUDIENCE, AUTUMBRA_GOOGLE_PUSH_SERVICE_ACCOUNT
- Health and Undo: AUTUMBRA_HEALTH_SECRET, AUTUMBRA_HEALTH_URL (#649), AUTUMBRA_UNDO_TOKEN_SECRET, AUTUMBRA_MAILBOX_WEBHOOK_SECRET
- Email: AUTUMBRA_SMTP_HOST, AUTUMBRA_SMTP_PORT, AUTUMBRA_SMTP_USER, AUTUMBRA_SMTP_PASSWORD, AUTUMBRA_SMTP_FROM
- One Enforce per client (#622): each client's Enforce room starts through Tank's rooms door (tank/rooms_door.py), so it needs no deployment-service names. AUTUMBRA_LIFECYCLE_KEY (on Tank and enforce-lifecycle only)
- Code-fix PRs: GHOST_GITHUB_TOKEN, GHOST_PATCH_PR_ENABLED

**Radix own-repository scan** (on Tank): TANK_GITHUB_READ_TOKEN, read access to Tervory-AI/tervory-tank for verifying the current main commit.

**Radix** (#651, breach watch): HIBP_API_KEY, only if Have I Been Pwned's domain search is free for your domains.

**Brains** (leave off until a brain is tested): MARKET_LAB_BRAIN_ENABLED, RADIX_BRAIN_ENABLED, TIGER_BRAIN_ENABLED, TISAN_BRAIN_ENABLED, GHOST_BRAIN_ENABLED, RIG_BRAIN_ENABLED, ZENAS_BRAIN_ENABLED, TRIGGER_BRAIN_ENABLED, SKALA_BRAIN_ENABLED (Skala's brain has no sandbox; it needs TANK_KEY_SKALA). Each brain runs on the servers beside its room, with its own sandbox, and does nothing until its switch is true. SANDBOX_KEY_MARKET_LAB, SANDBOX_KEY_RADIX, SANDBOX_KEY_TIGER, SANDBOX_KEY_TISAN, SANDBOX_KEY_GHOST, SANDBOX_KEY_RIG (a release stops without this one), SANDBOX_KEY_ZENAS, SANDBOX_KEY_TRIGGER: a long random value each (fill these now; the brain and its sandbox share it).

**Rig** (only at Custom Nation go-live): RIG_WIDGET_PUBLISHABLE_KEY. Rig 3D (off): HF_JOBS_TOKEN, HF_JOBS_NAMESPACE.

## B. ZA

The current layout has no ZA server: `ops/servers` has roles a, b and gpu, and za.tervory.com still points at the old ZA box. These are the names the ZA rooms read. They go in that server's settings once a ZA server is added.


**Trigger sign-in, ZA Tank consumer (names only):** TRIGGER_SIGNIN_CONFIG_TOKEN, TRIGGER_SIGNIN_SESSIONS_KEY


- LAWS_AFRICA_API_TOKEN (if not already set)
- Zenas training: HF_TOKEN, HF_ORG; HF_TRAIN_MAX_USD is optional (default 50); ZENAS_OWN_MODEL_KEY (#639, once that fix lands)

- LAWS_AFRICA_API_TOKEN (if not already set; question-time retrieval only, never training)
- ZENAS_REVIEW (ZA room; default off)
- ZA regulation email uses the same ZENAS_SMTP_HOST, ZENAS_SMTP_PORT, ZENAS_SMTP_USER, ZENAS_SMTP_PASSWORD, ZENAS_SMTP_FROM and ZENAS_SMTP_ALERT_ADDRESSES names above, on the ZA room.
- Existing Zenas training handoff: TANK_KEY_ZENAS on ZA Tank; its matching TANK_KEY on the ZA Zenas room. Never use the Workspace TANK_API_KEY for this room handoff.
- Zenas training: HF_TOKEN, HF_ORG; HF_TRAIN_MAX_USD is optional (default 50); ZENAS_OWN_MODEL_KEY (dedicated ZA llama.cpp server key)
- ZENAS_BRAIN_ENABLED (leave off), SANDBOX_KEY_ZENAS

## C. Domains and accounts (once, in GitHub, Cloudflare or the provider)

Public project/client IDs, native founder subjects and organisation links are produced by the Trigger sign-in setup job. They are not founder-entered settings. The generated setting names are TRIGGER_SIGNIN_ISSUER and TRIGGER_SIGNIN_CLIENT_ID. Tank stores the organisation-to-existing-tenant links; no JSON mapping is entered as a setting.

1. Cloudflare: the public hosts move to the servers' load balancers with `server-release` `op=cloudflare-apply` (hosts listed in `ops/servers/cloudflare_setup.py`). rig.tervory.com is one of them and goes to agent-rig for its paths. trigger.tervory.com is not in that list yet.
2. Database: the restricted database role that turns RLS on (#573).
3. Backups: a second offsite bucket (B2) for the 3-2-1 copy.
4. Meta: the Meta app and the WhatsApp business number (they produce the Trigger Facebook and WhatsApp values above).
5. Google Cloud: the project with Business Profile API access (it produces TRIGGER_GOOGLE_OAUTH_*).
6. GitHub repository secrets: CLI_RELEASE_SIGNING_KEY, CLI_RELEASE_SIGNING_PUBLIC_KEY. Only needed to sign CLI releases.

7. Radix deploy gate in GitHub: repository variable RADIX_DEPLOY_TENANT_ID is the founder workspace id; repository secret TANK_API_KEY reuses the existing Tank service key. No new key is created.
8. Diff gate in GitHub: add **diff-gate** as a required status check on main, beside ci-ok. Protected-file changes and removed tests are listed in the diff gate's receipt for review; there is no founder-unlock label (founder, 6 Dec 2026).

## D. Wording only you can write (legal text)

1. Radix: done (founder, 7 Dec 2026). The consent wording ships in Radix (`GET /passive/consent-wording`,2. Chat bot (**D2**): done (founder, 7 Dec 2026). Trigger has no notice of its own: the chat bot points visitors to Tervory's sign-up terms (`CLIENT_SIGNON_TERMS_URL` at `CLIENT_SIGNON_TERMS_VERSION`). A client may still save its own `privacy_notice` and `notice_version` with the confirmed `trigger.bot.settings` tool, and those win. Without either, visitor lead/quote capture stays disabled.tice before submission.


## Mobile push (general notification channel)

Association setting names: `MOBILE_APPLE_TEAM_ID`, `MOBILE_ANDROID_CERT_SHA256`
(comma-separated certificate fingerprints). Public association documents return
empty allowlists until real signing identities are configured; no placeholders.

Setting names only: `MOBILE_APNS_KEY`, `MOBILE_APNS_KEY_ID`,
`MOBILE_APNS_TEAM_ID`, `MOBILE_APNS_ENVIRONMENT` (`sandbox` or `production`),
`MOBILE_FCM_SERVICE_ACCOUNT_JSON`. Configure in Tank's server environment;
never ship credentials in the apps. Uses the existing `TANK_VAULT_KEY` to encrypt
phone tokens. No provider accounts or paid signing are created by this change.

Any product may call `POST /v1/mobile/notify` with its existing Tank room key
and `{tenant_id, user_id?, title, body, link}`. Omitting `user_id` addresses the
tenant's registered phones. Workspace links only; no product-specific subscriptions.
Delivery returns `sent`, `dead`, `failed`, `unavailable` counts; provider acceptance
is not a read receipt. Callers decide retries (repeating a successful call sends again).
APNs/FCM dead-token responses remove registrations; temporary/provider-auth failures
do not. Expired/revoked mobile sessions do not receive pushes. Sign-out revokes the
mobile session and deletes its registrations via `DELETE /api/mobile/session`.


**Street Law (ZA):** ZENAS_REVIEW is the existing room-wide review setting; Street Law still requires human review while pre-launch even when that setting is off. No Street Law key or bypass switch is added.

## WINDOW-AGENTS (user settings; no new server settings)

`credential_name` selects a GitHub token saved by the user in their own existing
Tank vault. `repo` selects their GitHub repository. `enabled` is the user's
per-repository PR review webhook opt-in. The window gives them the callback URL
and a generated webhook secret for GitHub's webhook form; the secret stays sealed
in their vault. The founder never collects users' GitHub tokens in chat.

The worker continues to use the existing Tank worker key, pause, region, resource
limits and code directory. There is no new model provider or paid route setting.

## Paid ladder decisions (tenant settings; no server setting)

`paid_step_settings.mode`: `ask` (default) or `auto`, stored separately for each tenant and exact `step_id`. The authenticated founder or tenant administrator can list steps at `GET /v1/command/paid-steps` and save one at `PUT /v1/command/paid-steps/{step_id}`. Workspace backend: `GET/PUT /settings/paid-steps/api`. These are database preferences, not new environment variables or paid-service keys. Pending approvals use existing /chats Confirm/Cancel cards. The platform control `paid_paused` (“Pause all paid work”) overrides every Auto setting and every prior approval. Settings screens await the Proposed paid-step frames in `codex/figma-w5`; see `docs/paid-steps/FRAMES.md`.
## E. Existing Tank tool controls

**Base Plugins:** base.vault (existing switch in `workspace/app/base/plugin-panel.ts`; off for the Plugins-off check, on for the API key, file, source link and MCP checks). Set this in Tank's existing tool controls.

## Rig store rooms (layout B)

**On Tervory's own servers (7 Dec 2026), none of the Coolify names below is needed.** Tank's rooms door (tank/rooms_door.py) records each store room, and server a's updater starts it from the signed release with the locked Rig image. The updater makes each room's database password on the server and fills RIG_ROOM_* and RIG_TRUSTED_PROXY_CIDRS itself. Set TANK_KEY_RIG, RIG_RETAILER_KEY and the R2 and SMTP names below once. A missing setting never stops a release; that room fails to start, and its order says so.



Per store application only: RIG_ROOM_DB_PASSWORD (unique URL-safe value), plus the existing names in the create receipt’s founder_fills. The lifecycle supplies RIG_ROOM_TENANT, RIG_ROOM_NAME, RIG_ROOM_DATA_VOLUME, RIG_ROOM_DB_VOLUME and RIG_ROOM_NETWORK; never edit these bindings. Existing R2 settings are needed for the retained bucket snapshot before destroy. See [Rig room operations](RIG-STORE-ROOMS.md).

Existing per-room names used by the room template and retention step: TANK_KEY_RIG, RIG_RETAILER_KEY, RIG_TRUSTED_PROXY_CIDRS, RIG_WIDGET_PUBLISHABLE_KEY, R2_ACCOUNT_ID, R2_ACCESS_KEY_ID_RIG, R2_SECRET_ACCESS_KEY_RIG. Store mail uses the existing SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD and SMTP_FROM names. These are names only; values belong in the owning application.

## Signed user assertions for product memory

DECISION Reuse each product's existing room key with a separate signing purpose. No shared cross-product signing key or new account.

Tank setting names: TANK_KEY_GHOST (Autumbra's existing Ghost room), TANK_KEY_BASE, TANK_KEY_MARKET_LAB, TANK_KEY_RADIX, TANK_KEY_RIG, TANK_KEY_SKALA, TANK_KEY_TIGER, TANK_KEY_TISAN, TANK_KEY_WORKSPACE, TANK_KEY_ZENAS, TANK_KEY_TRIGGER, TANK_KEY_OPLI.

Each owning product references only its matching Tank setting through its existing TANK_KEY setting (or its product-specific TANK_KEY name). Replay protection reuses that product's DATABASE_URL. Setting names only; no values belong here.

On server day, provision the ordinary room role first, then apply the corresponding room migration in `db/migrations/tenant_rls/` after its schema is initialized. Provision login authentication for the resulting `agent_<room>_admin` through the organisation secret manager. Supply that room’s connection in its organisation setting. Reapply the room migration after introducing tenant tables. Retire the shared room credential after all rooms have transitioned and the coordinator has verified its other consumers.
