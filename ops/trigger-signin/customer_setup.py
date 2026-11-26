"""Configure the separate customer instance through the supported admin APIs."""
import fcntl
import hashlib
import json
import os
import secrets
import sys
from pathlib import Path
from uuid import UUID

from branding import LABEL, configure_branding
from email_setup import configure_smtp
from provision import reserved_organisation
from setup import APP, OIDC_JSON_DEFAULTS, Configure, SetupError, configure_admin_name, setup_client
from trigger_customer_config import ISSUER, exact_origin, key_digest


def configure_client(api, bootstrap, tenant, spec, *, brand_root=Path("/brand")):
    if "origins_setting" in spec:
        named = {
            "TRIGGER_CUSTOMER_LOKD_ORIGINS": os.environ.get("TRIGGER_CUSTOMER_LOKD_ORIGINS"),
            "TRIGGER_CUSTOMER_TNGO_TV_ORIGINS": os.environ.get("TRIGGER_CUSTOMER_TNGO_TV_ORIGINS"),
            "TRIGGER_CUSTOMER_CUSTOM_NATION_ORIGINS": os.environ.get("TRIGGER_CUSTOMER_CUSTOM_NATION_ORIGINS"),
            "TRIGGER_CUSTOMER_AMMOSYNC_ORIGINS": os.environ.get("TRIGGER_CUSTOMER_AMMOSYNC_ORIGINS"),
        }
        sites = json.loads(named[spec["origins_setting"]] or "{}")
    else:
        sites = spec["origins"]
    if not isinstance(sites["production"], list) or not isinstance(sites["test"], list):
        raise SetupError("Customer origins refused")
    origins = sorted({exact_origin(value) for value in sites["production"] + sites["test"]})
    if not origins or not spec["name"].strip():
        raise SetupError("Customer organisation settings missing")
    org = reserved_organisation(api, tenant, ISSUER, bootstrap / "organisations.json")
    headers = {"x-zitadel-orgid": org}
    def call(method, path, **kwargs):
        return api.request(method, path, headers=headers, **kwargs)

    if call("GET", "/management/v1/orgs/me")["org"]["name"] != spec["name"]:
        call("PUT", "/management/v1/orgs/me", json={"name": spec["name"]})
    policy = "/management/v1/policies/label"
    current = call("GET", policy + "/_preview").get("policy", {})
    colours = spec["colours"]
    label = {**LABEL, **{k: colours[k] for k in ("primaryColor", "backgroundColor", "fontColor")}}
    for field in ("primaryColor", "backgroundColor", "fontColor"):
        label[field + "Dark"] = label[field]
    inherited = current.get("isDefault", False)
    changed = inherited or any(current.get(k) != v for k, v in label.items())
    if changed:
        call("POST" if inherited else "PUT", policy, json=label)
    marker = bootstrap / ("customer-brand-" + org + ".json")
    previous = json.loads(marker.read_text()) if marker.exists() else {}
    hashes = {}
    assets = brand_root / tenant
    for field, targets in [("logo", ("logo", "logo/dark", "icon", "icon/dark")), ("font", ("font",))]:
        filename, mime = spec[field]["file"], spec[field]["mime"]
        if Path(filename).name != filename:
            raise SetupError("Customer brand asset refused")
        original = (assets / filename).read_bytes()
        hashes[field] = [mime, hashlib.sha256(original).hexdigest()]
        if inherited or previous.get(field) != hashes[field]:
            for target in targets:
                call("POST", "/assets/v1/org/policy/label/" + target, files={"file": (filename, original, mime)})
            changed = True
    if changed:
        call("POST", policy + "/_activate", json={})
        pending = marker.with_suffix(".pending")
        pending.write_text(json.dumps(hashes))
        pending.replace(marker)
    # Each org owns a separate project and public client. Its audience cannot
    # be reused with a second widget key, even on an allowed origin.
    root = "/management/v1/projects"
    name = "Trigger sign-in"
    query = {"queries": [{"nameQuery": {"name": name, "method": "TEXT_QUERY_METHOD_EQUALS"}}]}
    projects = call("POST", root + "/_search", json=query).get("result", [])
    if len(projects) > 1:
        raise SetupError("Ambiguous customer project")
    if projects and projects[0]["details"]["resourceOwner"] != org:
        raise SetupError("Customer project owner refused")
    project = projects[0]["id"] if projects else call("POST", root, json={"name": name})["id"]
    apps = root + "/" + project + "/apps"
    desired = {**APP, "name": name, "appType": "OIDC_APP_TYPE_USER_AGENT",
               "grantTypes": ["OIDC_GRANT_TYPE_AUTHORIZATION_CODE"], "idTokenRoleAssertion": False,
               "redirectUris": [origin + "/" for origin in origins],
               "postLogoutRedirectUris": [origin + "/" for origin in origins]}
    found = call("POST", apps + "/_search", json=query).get("result", [])
    if len(found) > 1:
        raise SetupError("Ambiguous customer application")
    if found:
        actual = found[0]["oidcConfig"]
        if any(actual.get(k, OIDC_JSON_DEFAULTS.get(k, False)) != v for k, v in desired.items() if k != "name"):
            raise SetupError("Customer application settings differ")
        audience = actual["clientId"]
    else:
        audience = call("POST", apps + "/oidc", json=desired)["clientId"]
    return {"tenant_id": tenant, "organization_id": org, "client_id": audience, "origins": origins}


def main(bootstrap=Path("/bootstrap")):
    os.umask(0o077)
    if os.environ.get("TRIGGER_SIGNIN_ISSUER") != ISSUER:
        raise SetupError("Customer pool issuer refused")
    organisations = json.loads(os.environ["TRIGGER_CUSTOMER_ORGANISATIONS"])
    if not organisations:
        raise SetupError("Customer organisations missing")
    with (bootstrap / "customer.lock").open("a") as lock, setup_client(
        "http://customer-api:8080", ISSUER, bootstrap
    ) as client:
        fcntl.flock(lock, fcntl.LOCK_EX)
        api = Configure(client)
        api.configure_login()
        named = configure_admin_name(api, os.environ["TRIGGER_SIGNIN_ADMIN_EMAIL"],
                                     os.environ.get("TRIGGER_SIGNIN_ADMIN_DISPLAY_NAME", ""))
        configure_branding(api, bootstrap, Path("/app/brand"), ISSUER, named)
        configure_smtp(api)
        path = bootstrap / "widget-clients.json"
        key_file = bootstrap / "widget-keys.json"
        if path.exists() and not key_file.exists():
            raise SetupError("Customer widget key directory missing")
        keys = json.loads(key_file.read_text()) if key_file.exists() else {}
        result = {}
        for tenant, spec in organisations.items():
            tenant = str(UUID(tenant))
            if tenant not in keys:
                keys[tenant] = "cw_pub_" + secrets.token_urlsafe(24)
                pending = key_file.with_suffix(".pending")
                pending.write_text(json.dumps(keys))
                pending.replace(key_file)
            result[key_digest(keys[tenant])] = configure_client(api, bootstrap, tenant, spec)
        pending = path.with_suffix(".pending")
        pending.write_text(json.dumps(result))
        pending.replace(path)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("Trigger sign-in customer setup failed")
