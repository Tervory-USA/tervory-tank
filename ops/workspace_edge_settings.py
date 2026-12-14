#!/usr/bin/env python3
"""Fill the Workspace Worker's sign-in settings from the server settings (14 Dec 2026).

app.tervory.com is the tervory-workspace-edge Worker. Its sign-in settings were never set
there (the page answered "Workspace needs these settings: TANK_URL, ..."), so nobody could
sign in. The values already exist: Tank's key and the Workspace assertion key in the
SERVER_SETTINGS secrets, and the public sign-in IDs (project, Workspace client, organisation
-> tenant bindings, founders) in Tank's sign-in config, which server a's own Workspace serves
at window.tervory.com/api/trigger-signin/config to TRIGGER_SIGNIN_CONFIG_TOKEN.

  workspace_edge_settings.py check   names only: what the Worker has and what it would get
  workspace_edge_settings.py apply   put the missing or changed settings on the Worker

No value is printed. TRIGGER_SIGNIN_WORKSPACE_SECRET (the Worker's own session key) is made
here once, only when the Worker has none, so existing sessions survive a re-run.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import sys
import urllib.error
import urllib.request



def parse_settings(text: str) -> dict[str, str]:
    """SERVER_SETTINGS: one NAME=value per line (ops/servers/release.py parse_settings)."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            name, _, value = line.partition("=")
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name.strip()):
                values[name.strip()] = value.strip()
    return values

WORKER = "tervory-workspace-edge"
ISSUER = "https://auth.tervory.com"
CONFIG_URL = "https://window.tervory.com/api/trigger-signin/config"
# Cloudflare's browser integrity check refuses library user agents (the engine-live-proof 403).
AGENT = "Mozilla/5.0 (X11; Linux x86_64) TervoryOps/1.0 (+https://tervory.com)"
# Names reported (present or missing, never values) so the registration path can be judged.
REGISTRATION = ("CLIENT_SIGNON_REGISTRATION_ENABLED", "CLIENT_SIGNON_RATE_KEY", "CLIENT_SIGNON_ADDRESS_LIMIT",
                "CLIENT_SIGNON_NETWORK_LIMIT", "CLIENT_SIGNON_WINDOW_SECONDS", "CLIENT_SIGNON_PROVISION_TOKEN",
                "CLIENT_SIGNON_INGRESS_KEY", "CLIENT_SIGNON_TERMS_VERSION", "TANK_WORKSPACE_ASSERTION_KEY",
                "TRIGGER_SIGNIN_MACHINE_TOKEN")


def request(method: str, url: str, headers: dict[str, str], body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"User-Agent": AGENT, "Accept": "application/json", **headers,
                                          **({"Content-Type": "application/json"} if data else {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as reply:
            return json.loads(reply.read() or b"{}")
    except urllib.error.HTTPError as error:
        raise SystemExit(f"{method} {url.split('?')[0]} answered HTTP {error.code}") from None


def mask(value: str) -> str:
    if value and os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{value}")
    return value


def server_settings() -> dict[str, str]:
    values = parse_settings(os.environ.get("SERVER_SETTINGS_EXTRA", ""))
    values.update({k: v for k, v in parse_settings(os.environ.get("SERVER_SETTINGS", "")).items() if v})
    # The release derives these from the master key when unset (release.py DERIVED_SHARED_KEYS);
    # the Worker must hold the same values as Server A.
    if values.get("TRIGGER_SIGNIN_MASTERKEY"):
        import importlib.util
        from pathlib import Path
        spec = importlib.util.spec_from_file_location(
            "signin_system_key", Path(__file__).resolve().parent / "servers" / "signin_system_key.py")
        keys = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(keys)
        for name in ("TANK_WORKSPACE_ASSERTION_KEY", "CLIENT_SIGNON_INGRESS_KEY"):
            if not values.get(name):
                values[name] = keys.secret(values["TRIGGER_SIGNIN_MASTERKEY"], name)
    for value in values.values():
        mask(value)
    return values


def signin_config(token: str) -> dict:
    reply = request("GET", CONFIG_URL, {"x-trigger-signin-config": token})
    regions = reply.get("regions") or {}
    if reply.get("discovery"):
        print(f"Tank's sign-in discovery: {reply['discovery']}")
    print(f"Sign-in config regions: {', '.join(sorted(regions)) or 'none'}")
    record = regions.get("us-east")
    if record:
        print("  us-east fields: " + ", ".join(sorted(k for k, v in record.items() if v)))
    if not record or record.get("issuer") != ISSUER or not record.get("workspace_client_id") or not record.get("project_id"):
        raise SystemExit("Tank sign-in config has no complete us-east record")
    return record


# Sign-up form wording (founder chose open, rate-limited sign-up on 14 Dec 2026). A
# CLIENT_SIGNON_APPROVED_WORDING in SERVER_SETTINGS wins.
SIGNUP_WORDING = {
    "signon.heading": "Create your Tervory workspace",
    "signon.first_name": "First name",
    "signon.last_name": "Last name",
    "signon.email": "Work email",
    "signon.submit": "Create workspace",
    "signon.check_email": "Check your email for a link to finish setting up your workspace.",
    "signon.registration_unavailable": "Sign-up is not available right now. Please try again later.",
    "signon.invalid_contact": "Check your name and email, then try again.",
    "signon.registration_limited": "Too many sign-ups from here today. Please try again tomorrow.",
    # Client onboarding (workspace/app/onboarding/client/model.ts productWording needs every key).
    "signon.organisation": "Confirm your organisation",
    "signon.products": "Choose your products",
    "signon.continue": "Continue",
    "signon.accept_terms": "I accept the Tervory client terms",
    "signon.terms": "Read the client terms",
    "signon.store": "Your store",
    "signon.products_unavailable": "Products can't be switched on right now. Please try again.",
    "signon.catalogue": "Catalogue",
    "signon.connected": "Connected",
    "signon.pending": "Waiting",
    "signon.done": "Done",
    "signon.needs_attention": "Needs attention",
    "signon.added": "Added",
    "signon.updated": "Updated",
    "signon.rejected": "Rejected",
    "signon.context_unavailable": "Store details aren't available right now.",
    "signon.refresh": "Refresh",
    "signon.verified_email_required": "Verify your email first, then try again.",
    "signon.terms_required": "Accept the client terms to continue.",
    "signon.admin_required": "Only an organisation admin can choose products.",
    "signon.founder_revoked": "This product is not available for your organisation.",
    "signon.invite_only": "This product is by invitation only.",
    "signon.organisation_suspended": "Your organisation is paused. Contact Tervory.",
    "signon.invalid_products": "Choose at least one product.",
    "signon.terms_unavailable": "Products can't be switched on right now. Please try again later.",
    "signon.setup_summary": "Setup",
    "signon.active": "On",
    "signon.videos": "Videos",
    "signon.moments": "Shoppable moments",
    "signon.kiosk": "Kiosk",
    "signon.device_test": "Device test",
    "signon.unverified": "Not checked yet",
    "signon.team": "Invite your team",
    "signon.role": "Role",
    "signon.member": "Member",
    "signon.org_admin": "Admin",
    "signon.invite": "Send invite",
    "signon.invite_unavailable": "The invite couldn't be sent. Please try again.",
    "signon.product.base": "Base",
    "signon.product.tiger": "Tiger",
    "signon.product.market_lab": "Market Lab",
    "signon.product.rig": "Rig",
    "signon.product.tisan": "Tisan",
    "signon.product.radix": "Radix",
    "signon.product.zenas": "Zenas",
    "signon.product.zinzan": "Zin.Zan",
}
# The client terms page the product step links to (founder is publishing it on tervory.com).
TERMS_URL = "https://tervory.com/terms"


def wanted(settings: dict[str, str], record: dict) -> dict[str, str]:
    values = {
        "TANK_URL": "https://tank-api.tervory.com",
        "TANK_URL_US": "https://tank-api.tervory.com",
        "TANK_REGION": "us-east",
        "TANK_API_KEY": settings.get("TANK_API_KEY", ""),
        "TANK_WORKSPACE_ASSERTION_KEY": settings.get("TANK_WORKSPACE_ASSERTION_KEY", ""),
        "CLIENT_SIGNON_INGRESS_KEY": settings.get("CLIENT_SIGNON_INGRESS_KEY", ""),
        "TRIGGER_SIGNIN_ISSUER": ISSUER,
        "TRIGGER_SIGNIN_CLIENT_ID": record.get("client_id", ""),
        "TRIGGER_SIGNIN_WORKSPACE_CLIENT_ID": record["workspace_client_id"],
        "TRIGGER_SIGNIN_PROJECT_ID": record["project_id"],
        "TRIGGER_SIGNIN_ORG_TENANTS": json.dumps(record.get("organisations") or {}, sort_keys=True),
        "TERVORY_ADMIN_USER_IDS": ",".join(record.get("founders") or []),
        "NEXTAUTH_URL": "https://app.tervory.com",
        # The Worker shows the sign-up form only with both (workspace/app/sign-up).
        "CLIENT_SIGNON_REGISTRATION_ENABLED": settings.get("CLIENT_SIGNON_REGISTRATION_ENABLED") or "true",
        "CLIENT_SIGNON_APPROVED_WORDING": settings.get("CLIENT_SIGNON_APPROVED_WORDING") or json.dumps(SIGNUP_WORDING),
        "CLIENT_SIGNON_TERMS_URL": settings.get("CLIENT_SIGNON_TERMS_URL") or TERMS_URL,
        # The Zin.Zan account viewer (workspace/app/zinzan/viewer-bridge.ts): same defaults as the
        # server Workspace in docker-compose.yml. Without both, /v1/zinzan/private-viewer/* is 503.
        "ZINZAN_PRIVATE_ACCOUNT_BRIDGE": settings.get("ZINZAN_PRIVATE_ACCOUNT_BRIDGE") or "tank-signed-v1",
        "ZINZAN_CONSOLE_ORIGIN": settings.get("ZINZAN_CONSOLE_ORIGIN") or "https://zinzan.tervory.com",
    }
    if not values["TANK_API_KEY"]:
        raise SystemExit("SERVER_SETTINGS has no TANK_API_KEY")
    return {k: v for k, v in values.items() if v}


def unseal_token(sealed: str) -> str:
    import base64
    import importlib.util
    from pathlib import Path
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    spec = importlib.util.spec_from_file_location(
        "signin_system_key", Path(__file__).resolve().parent / "servers" / "signin_system_key.py")
    keys = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(keys)
    master = server_settings().get("TRIGGER_SIGNIN_MASTERKEY", "")
    n, d, p, q = keys.numbers(master)
    private = rsa.RSAPrivateNumbers(p, q, d, rsa.rsa_crt_dmp1(d, p), rsa.rsa_crt_dmq1(d, q), rsa.rsa_crt_iqmp(p, q),
                                    rsa.RSAPublicNumbers(keys.E, n)).private_key()
    plain = private.decrypt(base64.b64decode(sealed), padding.OAEP(
        mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None)).decode().strip()
    return mask(plain)


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else "check"
    if command not in ("check", "apply"):
        raise SystemExit(__doc__)
    account, token = os.environ.get("CLOUDFLARE_ACCOUNT_ID", ""), os.environ.get("CLOUDFLARE_API_TOKEN", "")
    sealed = os.environ.get("WORKER_TOKEN_SEALED", "").strip()
    if sealed:
        # A Workers-only Cloudflare token sealed (RSA-OAEP) to the sign-in's ops key, as signin-setup
        # takes the email token: the production token answers 403 on the Worker's secrets.
        token = unseal_token(sealed)
    if not account or not token:
        raise SystemExit("CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN must be set")
    settings = server_settings()
    prefixes = ("TRIGGER_SIGNIN_", "CLIENT_SIGNON_", "LIVE_CHECK_", "TANK_")
    print("Sign-in, registration and Tank settings present (names only): "
          + ", ".join(sorted(n for n, v in settings.items() if v and n.startswith(prefixes))))
    print("Server settings for registration and identity (names only):")
    for name in REGISTRATION:
        print(f"  {name}: {'set' if settings.get(name) else 'missing'}")
    config_token = settings.get("TRIGGER_SIGNIN_CONFIG_TOKEN", "")
    if not config_token:
        raise SystemExit("SERVER_SETTINGS has no TRIGGER_SIGNIN_CONFIG_TOKEN")
    record = signin_config(config_token)
    for value in (record.get("workspace_client_id"), record.get("project_id"), record.get("client_id")):
        mask(str(value or ""))
    print(f"Sign-in config: {len(record.get('organisations') or {})} tenant organisation(s), "
          f"{len(record.get('founders') or [])} founder subject(s)")
    api = f"https://api.cloudflare.com/client/v4/accounts/{account}/workers/scripts/{WORKER}/secrets"
    auth = {"Authorization": "Bearer " + token}
    present = {item["name"] for item in request("GET", api, auth).get("result", [])}
    values = wanted(settings, record)
    if "TRIGGER_SIGNIN_WORKSPACE_SECRET" not in present:
        values["TRIGGER_SIGNIN_WORKSPACE_SECRET"] = mask(secrets.token_urlsafe(48))
    print(f"Worker {WORKER} has: {', '.join(sorted(present)) or 'nothing'}")
    print(f"Worker {WORKER} gets: {', '.join(sorted(values))}")
    if command == "check":
        return 0
    for name, value in sorted(values.items()):
        request("PUT", api, auth, {"name": name, "text": value, "type": "secret_text"})
        print(f"  put {name}")
    after = {item["name"] for item in request("GET", api, auth).get("result", [])}
    missing = sorted(set(values) - after)
    if missing:
        raise SystemExit("Worker is still missing: " + ", ".join(missing))
    print("Worker settings are complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
