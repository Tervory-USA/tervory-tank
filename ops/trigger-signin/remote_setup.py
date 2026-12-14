"""Set up the sign-in from a GitHub runner, through auth.tervory.com, with the ops key.

14 Dec 2026: Server A's sign-in started on an empty database (the day-one move never ran and
the old backups can't be opened), so the founder chose a fresh setup. No admin credential
existed, so server-release now names a system user, tervory-ops, whose key derives from
TRIGGER_SIGNIN_MASTERKEY (ops/servers/signin_system_key.py). This script signs a short-lived
token with that key and runs the same steps as setup.py: the Tervory project and apps, the
login policy, the org name, the admin's name, branding and login texts, email, and (mode
reset) a password-reset email to the admin. Modes: pubkey (prints the ops key's public half, no network),
check (read only), apply, reset. apply takes SMTP_TOKEN_SEALED: a Cloudflare Email Sending
token sealed (RSA-OAEP-SHA256, base64) to that public key, so it never appears in a log; it
becomes the sender's password on Cloudflare's SMTP (smtp.mx.cloudflare.net:465, user api_token).
Prints names and states only, never a credential.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import base64

import httpx
import jwt
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "ops" / "servers"))
import signin_system_key
from setup import Configure, configure_admin_name, PROVIDER_DEFAULT

ISSUER = "https://auth.tervory.com"
UA = "Mozilla/5.0 (X11; Linux x86_64) TervoryOps/1.0 (+https://tervory.com)"
ORG_NAME = "Tervory"


def settings() -> dict[str, str]:
    values: dict[str, str] = {}
    for blob in (os.environ.get("SERVER_SETTINGS_EXTRA", ""), os.environ.get("SERVER_SETTINGS", "")):
        for line in blob.splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                name, _, value = line.partition("=")
                if value.strip():
                    values[name.strip()] = value.strip()
    if os.environ.get("GITHUB_ACTIONS") == "true":
        for value in values.values():
            if len(value) >= 6:
                print(f"::add-mask::{value}", flush=True)
    return values


def private_key(masterkey: str):
    n, d, p, q = signin_system_key.numbers(masterkey)
    return rsa.RSAPrivateNumbers(p, q, d, rsa.rsa_crt_dmp1(d, p), rsa.rsa_crt_dmq1(d, q), rsa.rsa_crt_iqmp(p, q),
                                 rsa.RSAPublicNumbers(signin_system_key.E, n)).private_key()


def unseal(masterkey: str, sealed: str) -> str:
    plain = private_key(masterkey).decrypt(base64.b64decode(sealed), padding.OAEP(
        mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None)).decode().strip()
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{plain}", flush=True)
    return plain


def tank_probe(masterkey: str) -> int:
    """Run Tank's start-up discovery calls (tank/trigger_signin_config.discover) as tervory-tank;
    print status codes and counts only."""
    n, d, p, q = signin_system_key.numbers(masterkey, signin_system_key.TANK_LABEL)
    key = rsa.RSAPrivateNumbers(p, q, d, rsa.rsa_crt_dmp1(d, p), rsa.rsa_crt_dmq1(d, q), rsa.rsa_crt_iqmp(p, q),
                                rsa.RSAPublicNumbers(signin_system_key.E, n)).private_key()
    now = int(time.time())
    bearer = jwt.encode({"iss": "tervory-tank", "sub": "tervory-tank", "aud": ISSUER, "iat": now, "exp": now + 600},
                        key, algorithm="RS256")
    out = {}
    for agent in ("Tervory-Tank/1.0", UA):
        with httpx.Client(base_url=ISSUER, timeout=30, headers={"Authorization": "Bearer " + bearer, "User-Agent": agent}) as c:
            r = c.get("/admin/v1/orgs/default")
            out[agent[:12] + " /admin/v1/orgs/default"] = r.status_code
            if not r.is_success:
                continue
            org = r.json()["org"]["id"]
            named = lambda name: {"query": {"limit": 2}, "queries": [{"nameQuery": {"name": name, "method": "TEXT_QUERY_METHOD_EQUALS"}}]}
            r = c.post("/management/v1/projects/_search", json=named("Tervory"), headers={"x-zitadel-orgid": org})
            out["projects"] = [r.status_code, len(r.json().get("result", [])) if r.is_success else None]
            if r.is_success and r.json().get("result"):
                pid = r.json()["result"][0]["id"]
                for name in ("Tervory CLI", "Tervory Workspace"):
                    r = c.post(f"/management/v1/projects/{pid}/apps/_search", json=named(name), headers={"x-zitadel-orgid": org})
                    out["app " + name] = [r.status_code, len(r.json().get("result", [])) if r.is_success else None]
            r = c.post("/admin/v1/members/_search", json={"query": {"limit": 100}})
            members = r.json().get("result", []) if r.is_success else []
            out["members"] = [r.status_code, len(members), sum("IAM_OWNER" in m.get("roles", []) for m in members)]
            for m in members:
                if "IAM_OWNER" in m.get("roles", []):
                    r = c.get("/management/v1/users/" + m["userId"], headers={"x-zitadel-orgid": org})
                    u = r.json().get("user", {}) if r.is_success else {}
                    out.setdefault("owners", []).append([r.status_code, u.get("human") is not None, u.get("details", {}).get("resourceOwner") == org])
    print(json.dumps(out, indent=1), flush=True)
    return 0


def token(masterkey: str) -> str:
    key = private_key(masterkey)
    now = int(time.time())
    return jwt.encode({"iss": signin_system_key.USER, "sub": signin_system_key.USER, "aud": ISSUER,
                       "iat": now, "exp": now + 1800}, key, algorithm="RS256")


class Api(Configure):
    """setup.Configure, but a refusal names the call and status (never a body)."""

    def request(self, method, path, **kwargs):
        response = self.client.request(method, path, **kwargs)
        if response.status_code == 405 and method == "PUT" and path == "/admin/v1/policies/lockout":
            # The pinned sign-in (v4.20) no longer takes this v1 call; its default lockout stays.
            print("lockout policy left at the sign-in's default (v1 update not offered)", flush=True)
            return {}
        if not response.is_success:
            raise SystemExit(f"{method} {path.split('?')[0]} refused: HTTP {response.status_code}")
        if not response.content:
            return {}
        result = response.json()
        return result if isinstance(result, dict) else {}


def admin_user(api: Api, email: str) -> dict | None:
    if email:
        found = api.request("POST", "/management/v1/users/_search", json={
            "query": {"limit": 2}, "queries": [{"emailQuery": {
                "emailAddress": email, "method": "TEXT_QUERY_METHOD_EQUALS_IGNORE_CASE"}}]}).get("result", [])
        if len(found) == 1:
            return found[0]
    members = api.request("POST", "/admin/v1/members/_search", json={"query": {"limit": 20}}).get("result", [])
    for member in members:
        user = api.request("GET", "/management/v1/users/" + str(member.get("userId"))).get("user", {})
        if isinstance(user.get("human"), dict):
            return user
    return None


def state(api: Api, email: str) -> dict:
    report: dict = {}
    org = api.request("GET", "/management/v1/orgs/me").get("org", {})
    report["org"] = {"id": org.get("id"), "name": org.get("name")}
    user = admin_user(api, email)
    if user:
        profile = user["human"].get("profile", {})
        report["admin"] = {"id": user.get("id"), "display_name": profile.get("displayName"),
                           "provider_default_name": bool(PROVIDER_DEFAULT.search(json.dumps(profile))),
                           "email_matches_setting": bool(email) and
                           user["human"].get("email", {}).get("email", "").lower() == email.lower()}
    smtp = api.request("POST", "/admin/v1/smtp/_search", json={}).get("result", [])
    report["smtp"] = [{"description": c.get("description"), "host": c.get("host"),
                       "sender": c.get("senderAddress"), "state": c.get("state")} for c in smtp]
    label = api.request("GET", "/admin/v1/policies/label").get("policy", {})
    report["branding"] = {"primary": label.get("primaryColor"), "logo": bool(label.get("logoUrl")),
                          "hide_suffix": bool(label.get("hideLoginNameSuffix")),
                          "watermark_off": bool(label.get("disableWatermark")), "default": label.get("isDefault")}
    projects = api.request("POST", "/management/v1/projects/_search", json={}).get("result", [])
    report["projects"] = [p.get("name") for p in projects]
    return report


def probe(client: httpx.Client) -> None:
    """Which APIs accept the ops token (status codes only); sets the org header when found."""
    report = {}
    response = client.post("/system/v1/instances/_search", json={"query": {"limit": 5}})
    report["system_instances"] = response.status_code
    instances = response.json().get("result", []) if response.is_success else []
    report["instance_count"] = len(instances)
    for path in ("/admin/v1/orgs/default", "/admin/v1/healthz",
                 "/auth/v1/users/me", "/management/v1/orgs/me"):
        report[path] = client.get(path).status_code
    if report["/management/v1/orgs/me"] != 200:
        default = client.get("/admin/v1/orgs/default")
        org_id = (default.json().get("org") or {}).get("id") if default.is_success else ""
        if org_id:
            client.headers["x-zitadel-orgid"] = org_id
            report["management_with_org_header"] = client.get("/management/v1/orgs/me").status_code
    challenge = client.get("/management/v1/orgs/me").headers.get("www-authenticate", "")
    report["www_authenticate"] = challenge[:200]
    print(json.dumps({"probe": report}, indent=1), flush=True)


def brand_assets(work: Path) -> Path:
    brand = work / "brand"
    brand.mkdir()
    shutil.copy(ROOT / "workspace/public/brand/tervory-logo.png", brand / "tervory-logo.png")
    shutil.copy(ROOT / "workspace/app/fonts/Inter-latin.woff2", brand / "Inter-latin.woff2")
    return brand


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["pubkey", "check", "apply", "reset", "tank-probe"])
    args = parser.parse_args(argv)
    values = settings()
    if not values.get("TRIGGER_SIGNIN_MASTERKEY"):
        raise SystemExit("SERVER_SETTINGS has no TRIGGER_SIGNIN_MASTERKEY")
    if args.mode == "pubkey":
        print(signin_system_key.public_pem(values["TRIGGER_SIGNIN_MASTERKEY"]))
        return 0
    if args.mode == "tank-probe":
        return tank_probe(values["TRIGGER_SIGNIN_MASTERKEY"])
    sealed = os.environ.get("SMTP_TOKEN_SEALED", "").strip()
    if sealed and not values.get("TRIGGER_SIGNIN_SMTP_PASSWORD"):
        values.update({"TRIGGER_SIGNIN_SMTP_HOST": "smtp.mx.cloudflare.net", "TRIGGER_SIGNIN_SMTP_PORT": "465",
                       "TRIGGER_SIGNIN_SMTP_USER": "api_token",
                       "TRIGGER_SIGNIN_SMTP_FROM": values.get("TRIGGER_SIGNIN_SMTP_FROM") or "noreply@tervory.com",
                       "TRIGGER_SIGNIN_SMTP_PASSWORD": unseal(values["TRIGGER_SIGNIN_MASTERKEY"], sealed)})
    email = values.get("TRIGGER_SIGNIN_ADMIN_EMAIL", "")
    os.environ.update({k: v for k, v in values.items() if k.startswith(("TRIGGER_SIGNIN_", "CLIENT_SIGNON_"))})
    with httpx.Client(base_url=ISSUER, timeout=60, follow_redirects=False,
                      headers={"User-Agent": UA, "Authorization": "Bearer " + token(values["TRIGGER_SIGNIN_MASTERKEY"])}) as client:
        api = Api(client)
        probe(client)
        print(json.dumps({"before": state(api, email)}, indent=1), flush=True)
        if args.mode == "check":
            return 0
        user = admin_user(api, email)
        if args.mode == "apply":
            org = api.request("GET", "/management/v1/orgs/me").get("org", {})
            if org.get("name") != ORG_NAME:
                api.request("PUT", "/management/v1/orgs/me", json={"name": ORG_NAME})
            result = api.run()
            print(json.dumps({"applications": result}), flush=True)
            admin_email = email or (user or {}).get("human", {}).get("email", {}).get("email", "")
            named = configure_admin_name(api, admin_email, values.get("TRIGGER_SIGNIN_ADMIN_DISPLAY_NAME", ""))
            from branding import configure_branding
            with tempfile.TemporaryDirectory() as tmp:
                configure_branding(api, Path(tmp), brand_assets(Path(tmp)), ISSUER, named)
            smtp_names = ("TRIGGER_SIGNIN_SMTP_HOST", "TRIGGER_SIGNIN_SMTP_PORT", "TRIGGER_SIGNIN_SMTP_USER",
                          "TRIGGER_SIGNIN_SMTP_FROM", "TRIGGER_SIGNIN_SMTP_PASSWORD")
            if all(values.get(n) for n in smtp_names):
                from email_setup import configure_smtp
                configure_smtp(api, os.environ)
                print("email sender configured", flush=True)
            else:
                print("email sender not configured: missing " + ", ".join(n for n in smtp_names if not values.get(n)))
            print(json.dumps({"after": state(api, email)}, indent=1), flush=True)
        if args.mode == "reset":
            if not user:
                raise SystemExit("admin user not found")
            api.request("POST", "/v2/users/" + str(user["id"]) + "/password_reset",
                        json={"sendLink": {"notificationType": "NOTIFICATION_TYPE_Email"}})
            print("password reset email requested for the admin", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
