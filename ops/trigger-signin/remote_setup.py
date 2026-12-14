"""Set up the sign-in from a GitHub runner, through auth.tervory.com, with the ops key.

14 Dec 2026: Server A's sign-in started on an empty database (the day-one move never ran and
the old backups can't be opened), so the founder chose a fresh setup. No admin credential
existed, so server-release now names a system user, tervory-ops, whose key derives from
TRIGGER_SIGNIN_MASTERKEY (ops/servers/signin_system_key.py). This script signs a short-lived
token with that key and runs the same steps as setup.py: the Tervory project and apps, the
login policy, the org name, the admin's name, branding and login texts, email, and (mode
reset) a password-reset email to the admin. Modes: pubkey (prints the ops key's public half, no network),
check (read only), apply, reset, signup, tenants, testlogin (a derived password and
verified email for Tervory's own @tervory.com test tenants). apply takes SMTP_TOKEN_SEALED: a Cloudflare Email Sending
token sealed (RSA-OAEP-SHA256, base64) to that public key, so it never appears in a log; it
becomes the sender's password on Cloudflare's SMTP (smtp.mx.cloudflare.net:465, user api_token).
Prints names and states only, never a credential.
"""
from __future__ import annotations

import argparse
import json
import re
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


def signup(people: str) -> int:
    """Sign people up through app.tervory.com's own form, as a visitor would: "First Last email;...".
    Prints each answer's status and key only."""
    failed = 0
    with httpx.Client(timeout=60, headers={"User-Agent": UA, "Origin": "https://app.tervory.com",
                                           "Referer": "https://app.tervory.com/sign-up"}) as client:
        for entry in filter(None, (e.strip() for e in people.split(";"))):
            first, last, email = entry.split()
            reply = client.post("https://app.tervory.com/sign-up/submit",
                                json={"first_name": first, "last_name": last, "email": email})
            key = reply.json().get("key") if reply.headers.get("content-type", "").startswith("application/json") else "-"
            print(f"{first} {last}: HTTP {reply.status_code} {key}", flush=True)
            failed += reply.status_code != 202
    return 1 if failed else 0


# Test tenants Tervory signed up for itself (14 Dec 2026): addresses on tervory.com that forward
# to the founder. Only these get a sign-in password from mode testlogin.
TEST_DOMAIN = "@tervory.com"


def test_password(masterkey: str, user_id: str) -> str:
    """The test admin's password: derived from the master key, never stored or printed."""
    return "Tv" + signin_system_key.secret(masterkey, "TEST_SIGNIN_PASSWORD " + user_id)[:30] + "A!"


def tenant_admins(api) -> list[dict]:
    """Every "Tervory tenant <uuid> <org>" organisation's users: tenant, org, user id, email, state."""
    people = []
    found = api.request("POST", "/v2/organizations/_search", json={"query": {"limit": 100}}).get("result", [])
    for org in found:
        match = re.fullmatch(r"Tervory tenant ([0-9a-f-]{36}) ([0-9]+)", org.get("name", ""))
        if not match:
            continue
        users = api.request("POST", "/management/v1/users/_search", json={"query": {"limit": 5}},
                            headers={"x-zitadel-orgid": org["id"]}).get("result", [])
        for u in users:
            people.append({"tenant": match.group(1), "org": org["id"], "user": u.get("id"),
                           "email": u.get("human", {}).get("email", {}).get("email", ""), "state": u.get("state"),
                           "verified": bool(u.get("human", {}).get("email", {}).get("isEmailVerified"))})
    return people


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
            # The sign-in's error message names the rule (never a credential); bodies sent are not echoed.
            reason = ""
            if response.status_code in (400, 409, 412):
                try:
                    reason = " " + str(response.json().get("message", ""))[:200]
                except ValueError:
                    pass
            raise SystemExit(f"{method} {path.split('?')[0]} refused: HTTP {response.status_code}{reason}")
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
    parser.add_argument("mode", choices=["pubkey", "check", "apply", "reset", "signup", "tenants", "testlogin", "walkpasswords"])
    args = parser.parse_args(argv)
    values = settings()
    if args.mode == "signup":
        return signup(os.environ.get("SIGNUP_PEOPLE", ""))
    if not values.get("TRIGGER_SIGNIN_MASTERKEY"):
        raise SystemExit("SERVER_SETTINGS has no TRIGGER_SIGNIN_MASTERKEY")
    if args.mode == "pubkey":
        print(signin_system_key.public_pem(values["TRIGGER_SIGNIN_MASTERKEY"]))
        return 0
    sealed = os.environ.get("SMTP_TOKEN_SEALED", "").strip()
    if sealed and not values.get("TRIGGER_SIGNIN_SMTP_PASSWORD"):
        values.update({"TRIGGER_SIGNIN_SMTP_HOST": "smtp.mx.cloudflare.net", "TRIGGER_SIGNIN_SMTP_PORT": "465",
                       "TRIGGER_SIGNIN_SMTP_USER": "api_token",
                       "TRIGGER_SIGNIN_SMTP_FROM": values.get("TRIGGER_SIGNIN_SMTP_FROM") or "noreply@tervory.com",
                       "TRIGGER_SIGNIN_SMTP_PASSWORD": unseal(values["TRIGGER_SIGNIN_MASTERKEY"], sealed)})
    # Tervory's own sign-up is on (compose default, founder 14 Dec 2026), so the sign-in's
    # native self-registration stays off (setup.py configure_login).
    values.setdefault("CLIENT_SIGNON_REGISTRATION_ENABLED", "true")
    email = values.get("TRIGGER_SIGNIN_ADMIN_EMAIL", "")
    os.environ.update({k: v for k, v in values.items() if k.startswith(("TRIGGER_SIGNIN_", "CLIENT_SIGNON_"))})
    with httpx.Client(base_url=ISSUER, timeout=60, follow_redirects=False,
                      headers={"User-Agent": UA, "Authorization": "Bearer " + token(values["TRIGGER_SIGNIN_MASTERKEY"])}) as client:
        api = Api(client)
        if args.mode == "walkpasswords":
            # The last stdout line is the JSON (client-walkthrough.yml); every password is masked first.
            found = {}
            for person in tenant_admins(api):
                email = person["email"].lower()
                if email.endswith(TEST_DOMAIN):
                    found[email] = test_password(values["TRIGGER_SIGNIN_MASTERKEY"], person["user"])
                    if os.environ.get("GITHUB_ACTIONS") == "true":
                        print(f"::add-mask::{found[email]}", flush=True)
            print(json.dumps(found))
            return 0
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
        if args.mode == "tenants":
            for person in tenant_admins(api):
                print(json.dumps({"tenant": person["tenant"], "org": person["org"],
                                  "users": [[person["user"], person["email"], person["state"]]]}), flush=True)
        if args.mode == "testlogin":
            # Sign-in for Tervory's own test tenants only, so the signed-in walkthrough can run on
            # a runner (client-walkthrough.yml derives the same password from the master key).
            wanted = {e.strip().lower() for e in os.environ.get("TEST_EMAILS", "").split(",") if e.strip()}
            done = 0
            for person in tenant_admins(api):
                email = person["email"].lower()
                if not email.endswith(TEST_DOMAIN) or (wanted and email not in wanted):
                    continue
                org = {"x-zitadel-orgid": person["org"]}
                if not person["verified"]:
                    # A code returned to this run (no email sent), then verified at once. SetEmail
                    # with the same address is refused as "not changed" and leaves it unverified.
                    code = api.request("POST", f"/v2/users/{person['user']}/email/resend",
                                       json={"returnCode": {}}, headers=org).get("verificationCode", "")
                    if os.environ.get("GITHUB_ACTIONS") == "true" and code:
                        print(f"::add-mask::{code}", flush=True)
                    api.request("POST", f"/v2/users/{person['user']}/email/verify",
                                json={"verificationCode": code}, headers=org)
                api.request("POST", f"/v2/users/{person['user']}/password", headers=org, json={
                    "newPassword": {"password": test_password(values["TRIGGER_SIGNIN_MASTERKEY"], person["user"]),
                                    "changeRequired": False}})
                print(f"test sign-in ready: tenant {person['tenant']} ({email})", flush=True)
                done += 1
            if not done:
                raise SystemExit("no test tenant admin found")
        if args.mode == "reset":
            if not user:
                raise SystemExit("admin user not found")
            api.request("POST", "/v2/users/" + str(user["id"]) + "/password_reset",
                        json={"sendLink": {"notificationType": "NOTIFICATION_TYPE_Email"}})
            print("password reset email requested for the admin", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
