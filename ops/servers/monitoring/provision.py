#!/usr/bin/env python3
"""Put the founder's monitoring into Grafana Cloud and Cloudflare (founder, 25 Nov 2026).

Everything is code in this folder; this script only sends it. Idempotent: a second run
changes nothing, except that the contact point URLs are written again on every apply (Grafana
never returns them, so they cannot be compared; writing the same value has no effect). Settings by name only (values come from the environment of
.github/workflows/monitoring.yml, never from the repository, never printed):

  GRAFANA_CLOUD_STACK_URL       https://<stack>.grafana.net (variable)
  GRAFANA_CLOUD_TOKEN           service account token, role Admin (secret)
  ALERT_EMAIL                   where alert emails go; several separated by ";" (variable)
  ALERT_ONCALL_URL              Grafana IRM integration URL (secret): push to the founder's phone
                                through the Grafana IRM mobile app
  ALERT_WEBHOOK_URL             optional (secret): another channel that takes Grafana's webhook
  CLOUDFLARE_API_TOKEN          existing server-release token, plus Account > Notifications: Edit
  CLOUDFLARE_ACCOUNT_ID         existing variable
  CLOUDFLARE_ALERT_WEBHOOK_URL  optional (secret): Grafana IRM "Webhook" integration URL, so
                                Cloudflare's load balancer health alerts reach the same phone

What it sends:
  folder         "Tervory servers" (uid tervory-servers)
  dashboards     dashboards/overview.json, logs.json, costs.json
  contact point  "Tervory founder": Grafana IRM (push), email, and the optional webhook
  policy         every alert goes to "Tervory founder", grouped by alert and server
  alert rules    alerts.json (the datasource uids are this stack's metrics and logs)
  Cloudflare     a Load Balancing health notification for both server pools (pool and endpoint
                 health, unhealthy and healthy) to ALERT_EMAIL and CLOUDFLARE_ALERT_WEBHOOK_URL

  provision.py check   validate the files here (no network; CI runs this)
  provision.py plan    read Grafana Cloud and Cloudflare, print what would change, write nothing
  provision.py apply   make the changes
  provision.py plan --grafana-only --email-only
                      email for these rules only; never write the notification policy tree
"""
from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve().parent
FOLDER_UID = "tervory-servers"
FOLDER_TITLE = "Tervory servers"
CONTACT_POINT = "Tervory founder"
EMAIL_CONTACT = "Tervory server alerts email"
EMAIL_UID = "tervory-servers-email-v1"
EMAIL_NOTIFICATION = {"receiver": EMAIL_CONTACT, "group_by": ["alertname", "server"],
                      "group_wait": "30s", "group_interval": "5m", "repeat_interval": "4h"}
DASHBOARDS = ("overview", "logs", "costs")
CF_POLICY = "tervory-servers load balancing health"
CF_WEBHOOK = "tervory-founder"
REQUIRED_ALERTS = {
    "tervory-server-down-a", "tervory-server-down-b", "tervory-service-unhealthy", "tervory-disk-over-80",
    "tervory-memory-over-90", "tervory-error-rate-spike", "tervory-deploy-rolled-back", "tervory-backups-missing",
    "tervory-database-backup-missing-main", "tervory-database-backup-missing-za", "tervory-database-takeover",
    "tervory-database-standby-behind",
}


class ConfigError(SystemExit):
    pass


def load_dashboards() -> dict[str, dict]:
    return {name: json.loads((HERE / "dashboards" / f"{name}.json").read_text()) for name in DASHBOARDS}


def load_alerts() -> list[dict]:
    return json.loads((HERE / "alerts.json").read_text())


def check(dashboards: dict[str, dict], groups: list[dict]) -> list[str]:
    """Shape checks Grafana would otherwise only report at apply time. Returns a summary."""
    uids = set()
    for name, board in dashboards.items():
        if not re.fullmatch(r"tervory-[a-z-]+", board.get("uid", "")) or board["uid"] in uids:
            raise ConfigError(f"dashboard {name}: uid missing, malformed or repeated")
        uids.add(board["uid"])
        variables = {v["name"]: v for v in board["templating"]["list"]}
        if variables.get("prom", {}).get("type") != "datasource" or variables.get("logs", {}).get("type") != "datasource":
            raise ConfigError(f"dashboard {name}: needs the prom and logs datasource variables")
        ids, cells = set(), set()
        for panel in board["panels"]:
            if panel["id"] in ids:
                raise ConfigError(f"dashboard {name}: panel id {panel['id']} repeated")
            ids.add(panel["id"])
            g = panel["gridPos"]
            if g["x"] < 0 or g["w"] < 1 or g["x"] + g["w"] > 24 or g["h"] < 1:
                raise ConfigError(f"dashboard {name}: panel {panel['title']!r} is outside the 24-column grid")
            for x in range(g["x"], g["x"] + g["w"]):
                for y in range(g["y"], g["y"] + g["h"]):
                    if (x, y) in cells:
                        raise ConfigError(f"dashboard {name}: panel {panel['title']!r} overlaps another")
                    cells.add((x, y))
            if panel["type"] == "row":
                continue
            for target in panel.get("targets") or []:
                uid = (target.get("datasource") or panel.get("datasource") or {}).get("uid")
                if uid not in ("${prom}", "${logs}"):
                    raise ConfigError(f"dashboard {name}: panel {panel['title']!r} must use $prom or $logs")
                if not target.get("expr"):
                    raise ConfigError(f"dashboard {name}: panel {panel['title']!r} has an empty query")
    seen = set()
    for group in groups:
        if group.get("folderUid") != FOLDER_UID or not isinstance(group.get("interval"), int):
            raise ConfigError("alert group: folderUid must be tervory-servers and interval a number of seconds")
        for rule in group["rules"]:
            uid = rule["uid"]
            if uid in seen or len(uid) > 40:
                raise ConfigError(f"alert {uid}: uid repeated or longer than Grafana's 40 characters")
            seen.add(uid)
            refs = {d["refId"] for d in rule["data"]}
            if rule["condition"] not in refs:
                raise ConfigError(f"alert {uid}: condition {rule['condition']} is not one of its queries")
            for d in rule["data"]:
                if d["datasourceUid"] not in ("${PROM}", "${LOGS}", "__expr__"):
                    raise ConfigError(f"alert {uid}: unknown datasource {d['datasourceUid']}")
                model = d["model"]
                if d["datasourceUid"] == "__expr__":
                    used = set(re.findall(r"\$([A-Z])\b", model.get("expression", ""))) | (
                        {model["expression"]} if model.get("type") in ("reduce", "threshold") else set())
                    if not used or not used <= refs - {d["refId"]}:
                        raise ConfigError(f"alert {uid}: expression {d['refId']} refers to a missing query")
                elif not model.get("expr"):
                    raise ConfigError(f"alert {uid}: query {d['refId']} is empty")
            if rule["noDataState"] not in ("OK", "NoData", "Alerting") or rule["execErrState"] not in ("OK", "Error", "Alerting"):
                raise ConfigError(f"alert {uid}: unknown no-data or error state")
            if not re.fullmatch(r"\d+[smh]", rule["for"]):
                raise ConfigError(f"alert {uid}: 'for' must look like 3m")
            if rule["labels"].get("team") != "founder" or not rule["annotations"].get("summary"):
                raise ConfigError(f"alert {uid}: needs team=founder and a summary")
            # Grafana v12 AlertRule.SetDashboardAndPanelFromAnnotations requires a pair.
            annotations = rule["annotations"]
            dashboard, panel = annotations.get("__dashboardUid__", ""), annotations.get("__panelId__", "")
            if bool(dashboard) != bool(panel):
                raise ConfigError(f"alert {uid}: both annotations __dashboardUid__ and __panelId__ must be specified")
            if dashboard and (not isinstance(panel, str) or not re.fullmatch(r"[+-]?[0-9]+", panel)
                              or not -(2**63) <= int(panel) < 2**63):
                raise ConfigError(f"alert {uid}: __panelId__ must be a valid integer Panel ID")
    missing = REQUIRED_ALERTS - seen
    if missing:
        raise ConfigError("alerts missing: " + ", ".join(sorted(missing)))
    return [f"{len(dashboards)} dashboards", f"{len(seen)} alert rules"]


# ---------------------------------------------------------------- Grafana Cloud

class Grafana:
    def __init__(self, url: str, token: str, *, opener: Callable = urllib.request.urlopen) -> None:
        if not re.fullmatch(r"https://[a-z0-9-]+\.grafana\.net/?", url or ""):
            raise ConfigError("GRAFANA_CLOUD_STACK_URL must look like https://<stack>.grafana.net")
        if not token:
            raise ConfigError("GRAFANA_CLOUD_TOKEN is not set")
        self.base, self.token, self.opener = url.rstrip("/"), token, opener

    def call(self, method: str, path: str, body: object | None = None, *, missing_ok: bool = False) -> object:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json", "Accept": "application/json",
            # Rules and contact points stay editable here (code is the source; the UI can be used in an emergency).
            "X-Disable-Provenance": "true"})
        try:
            with self.opener(request, timeout=30) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            if missing_ok and error.code == 404:
                return None
            detail = error.read(300).decode(errors="replace")
            raise SystemExit(f"Grafana {method} {path.split('?')[0]}: HTTP {error.code} {detail}") from None
        return json.loads(raw) if raw.strip() else {}


def pick_datasource(sources: list[dict], kind: str, suffix: str) -> str:
    found = [s for s in sources if s.get("type") == kind]
    preferred = [s for s in found if str(s.get("name", "")).endswith(suffix)]
    if not (preferred or found):
        raise SystemExit(f"this Grafana Cloud stack has no {kind} data source")
    return (preferred or found)[0]["uid"]


def contact_integrations(env: dict[str, str]) -> list[dict]:
    emails = [e.strip() for e in env.get("ALERT_EMAIL", "").split(";") if e.strip()]
    if not emails or not all(re.fullmatch(r"[^@\s;]+@[^@\s;]+\.[a-z]{2,}", e, re.I) for e in emails):
        raise ConfigError("ALERT_EMAIL must be one or more addresses separated by ;")
    if not re.fullmatch(r"https://\S+", env.get("ALERT_ONCALL_URL", "")):
        raise ConfigError("ALERT_ONCALL_URL must be the Grafana IRM integration URL (https://...)")
    out = [{"uid": "tervory-founder-irm", "name": CONTACT_POINT, "type": "oncall",
            "settings": {"url": env["ALERT_ONCALL_URL"]}, "disableResolveMessage": False},
           {"uid": "tervory-founder-email", "name": CONTACT_POINT, "type": "email",
            "settings": {"addresses": ";".join(emails), "singleEmail": True}, "disableResolveMessage": False}]
    if env.get("ALERT_WEBHOOK_URL"):
        if not re.fullmatch(r"https://\S+", env["ALERT_WEBHOOK_URL"]):
            raise ConfigError("ALERT_WEBHOOK_URL must be an https URL")
        out.append({"uid": "tervory-founder-webhook", "name": CONTACT_POINT, "type": "webhook",
                    "settings": {"url": env["ALERT_WEBHOOK_URL"], "httpMethod": "POST"}, "disableResolveMessage": False})
    return out


POLICY = {"receiver": CONTACT_POINT, "group_by": ["alertname", "server"], "group_wait": "30s",
          "group_interval": "5m", "repeat_interval": "4h"}


def with_datasources(groups: list[dict], prom: str, logs: str) -> list[dict]:
    text = json.dumps(groups).replace('"${PROM}"', json.dumps(prom)).replace('"${LOGS}"', json.dumps(logs))
    return for_layout(json.loads(text))


def for_layout(groups: list[dict], layout_path: Path | None = None) -> list[dict]:
    """Pause alerts for servers/regions absent from ops/servers/layout.json (e.g. slim Server A)."""
    path = layout_path or (HERE.parent / "layout.json")
    if not path.exists():
        return groups
    data = json.loads(path.read_text())
    servers = set(data.get("servers") or ("a", "b"))
    layout = data.get("layout", "full")
    paused = set()
    if "b" not in servers:
        paused.add("tervory-server-down-b")
    if layout != "full":
        paused.add("tervory-database-backup-missing-za")
    if not paused:
        return groups
    out = copy.deepcopy(groups)
    for group in out:
        for rule in group.get("rules", []):
            if rule.get("uid") in paused:
                rule["isPaused"] = True
    return out


def same(have: dict | None, want: dict, keys: tuple[str, ...]) -> bool:
    return have is not None and all(have.get(k) == want.get(k) for k in keys)


def with_query_defaults(rule: dict) -> dict:
    """Compare only known omitted defaults from Grafana v12 AlertQuery.InitDefaults.

    Keep explicit values and every unknown field, so custom query changes still fail ownership.
    https://github.com/grafana/grafana/blob/v12.0.0/pkg/services/ngalert/models/alert_query.go
    """
    result = copy.deepcopy(rule)
    for query in result["data"]:
        query.setdefault("queryType", "")
        query["model"].setdefault("intervalMs", 1000)
        query["model"].setdefault("maxDataPoints", 43200)
    return result


class Run:
    def __init__(self, apply: bool) -> None:
        self.apply, self.changes = apply, []

    def change(self, label: str, action: Callable[[], object]) -> object:
        self.changes.append(label)
        return action() if self.apply else None


def provision_grafana(g: Grafana, env: dict[str, str], run: Run) -> None:
    dashboards, groups = load_dashboards(), load_alerts()
    check(dashboards, groups)
    sources = g.call("GET", "/api/datasources") or []
    prom = pick_datasource(sources, "prometheus", "-prom")
    logs = pick_datasource(sources, "loki", "-logs")

    folder = g.call("GET", f"/api/folders/{FOLDER_UID}", missing_ok=True)
    if folder is None:
        run.change(f"create folder {FOLDER_TITLE}",
                   lambda: g.call("POST", "/api/folders", {"uid": FOLDER_UID, "title": FOLDER_TITLE}))

    for name, board in dashboards.items():
        have = g.call("GET", f"/api/dashboards/uid/{board['uid']}", missing_ok=True)
        current = (have or {}).get("dashboard") or {}
        comparable = {k: v for k, v in current.items() if k not in ("id", "version")}
        if comparable != board or (have or {}).get("meta", {}).get("folderUid") != FOLDER_UID:
            body = {"dashboard": {**copy.deepcopy(board), "id": None}, "folderUid": FOLDER_UID, "overwrite": True,
                    "message": "tervory-tank ops/servers/monitoring"}
            run.change(f"upsert dashboard {board['title']}", lambda body=body: g.call("POST", "/api/dashboards/db", body))

    existing = {cp.get("uid"): cp for cp in (g.call("GET", "/api/v1/provisioning/contact-points") or [])}
    for integration in contact_integrations(env):
        have = existing.get(integration["uid"])
        # Grafana never returns secret settings (URLs) in clear, so an existing integration is
        # rewritten on apply: the value may have changed, and writing the same value is harmless.
        label = (f"write contact point {CONTACT_POINT} ({integration['type']}; Grafana hides its URL, so it is always written)"
                 if have else f"create contact point {CONTACT_POINT} ({integration['type']})")
        if have and have.get("type") == integration["type"] and integration["type"] == "email" and \
                (have.get("settings") or {}).get("addresses") == integration["settings"]["addresses"]:
            continue
        if have:
            run.change(label, lambda i=integration: g.call("PUT", f"/api/v1/provisioning/contact-points/{i['uid']}", i))
        else:
            run.change(label, lambda i=integration: g.call("POST", "/api/v1/provisioning/contact-points", i))

    policy = g.call("GET", "/api/v1/provisioning/policies") or {}
    if not same(policy, POLICY, tuple(POLICY)) or policy.get("routes"):
        run.change(f"route every alert to {CONTACT_POINT}",
                   lambda: g.call("PUT", "/api/v1/provisioning/policies", POLICY))

    keys = ("title", "condition", "data", "for", "noDataState", "execErrState", "labels", "annotations", "isPaused")
    for group in with_datasources(groups, prom, logs):
        path = f"/api/v1/provisioning/folder/{FOLDER_UID}/rule-groups/{urllib.parse.quote(group['title'])}"
        have = g.call("GET", path, missing_ok=True) or {}
        have_rules = {r.get("uid"): r for r in have.get("rules") or []}
        unchanged = have.get("interval") == group["interval"] and set(have_rules) == {r["uid"] for r in group["rules"]} \
            and all(same(have_rules[r["uid"]], r, keys) for r in group["rules"])
        if not unchanged:
            body = {**group, "rules": [{**r, "folderUID": FOLDER_UID, "ruleGroup": group["title"]} for r in group["rules"]]}
            run.change(f"set alert rules {group['title']} ({len(group['rules'])})", lambda p=path, b=body: g.call("PUT", p, b))


def provision_grafana_email(g: Grafana, env: dict[str, str], run: Run) -> None:
    """Opt-in v1 per-rule routing, with a read-only preflight before any writes.

    Contract: Grafana v12.0.0 ProvisionedAlertRule.notification_settings, not a policy PUT:
    https://github.com/grafana/grafana/blob/v12.0.0/pkg/services/ngalert/api/tooling/definitions/provisioning_alert_rules.go
    Existing contacts are never updated. Only exact source-owned rule groups may be adopted;
    unfamiliar rules/routing stop the operation rather than replacing someone else's policy.
    """
    emails = [e.strip() for e in env.get("ALERT_EMAIL", "").split(";") if e.strip()]
    if not emails or not all(re.fullmatch(r"[^@\s;]+@[^@\s;]+\.[a-z]{2,}", e, re.I) for e in emails):
        raise ConfigError("ALERT_EMAIL must be one or more addresses separated by ;")
    contact = {"uid": EMAIL_UID, "name": EMAIL_CONTACT, "type": "email",
               "settings": {"addresses": ";".join(emails), "singleEmail": True}, "disableResolveMessage": False}
    dashboards, groups = load_dashboards(), load_alerts()
    check(dashboards, groups)
    health = g.call("GET", "/api/health")
    version = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:[-+].*)?", str((health or {}).get("version", "")))
    if not version or int(version[1]) < 12:
        raise ConfigError("email-only requires a known Grafana 12+ v1 per-rule notification API")
    sources = g.call("GET", "/api/datasources") or []
    groups = with_datasources(groups, pick_datasource(sources, "prometheus", "-prom"),
                              pick_datasource(sources, "loki", "-logs"))
    contacts = g.call("GET", "/api/v1/provisioning/contact-points")
    if not isinstance(contacts, list) or not all(isinstance(cp, dict) for cp in contacts):
        raise ConfigError("cannot verify email contact ownership")
    matches = [cp for cp in contacts if cp.get("uid") == EMAIL_UID or cp.get("name") == EMAIL_CONTACT]
    if matches and (len(matches) != 1 or not same(matches[0], contact, tuple(contact))):
        raise ConfigError("dedicated email contact conflicts with an existing contact; nothing changed")

    # Gather every proposed write first. Unknown ownership fails before even folder/dashboard writes.
    changes: list[tuple[str, Callable[[], object]]] = []
    folder = g.call("GET", f"/api/folders/{FOLDER_UID}", missing_ok=True)
    if folder is not None and (folder.get("uid") != FOLDER_UID or folder.get("title") != FOLDER_TITLE):
        raise ConfigError("cannot verify monitoring folder ownership")
    if folder is None:
        changes.append((f"create folder {FOLDER_TITLE}",
                        lambda: g.call("POST", "/api/folders", {"uid": FOLDER_UID, "title": FOLDER_TITLE})))
    for board in dashboards.values():
        have = g.call("GET", f"/api/dashboards/uid/{board['uid']}", missing_ok=True)
        if have is not None:
            current = {k: v for k, v in have.get("dashboard", {}).items() if k not in ("id", "version")}
            if current != board or have.get("meta", {}).get("folderUid") != FOLDER_UID:
                raise ConfigError("existing monitoring dashboard differs; nothing changed")
        else:
            body = {"dashboard": {**copy.deepcopy(board), "id": None}, "folderUid": FOLDER_UID, "overwrite": False}
            changes.append((f"create dashboard {board['title']}", lambda b=body: g.call("POST", "/api/dashboards/db", b)))
    if not matches:
        changes.append((f"create contact point {EMAIL_CONTACT} (email)",
                        lambda: g.call("POST", "/api/v1/provisioning/contact-points", contact)))
    for group in groups:
        path = f"/api/v1/provisioning/folder/{FOLDER_UID}/rule-groups/{urllib.parse.quote(group['title'])}"
        have = g.call("GET", path, missing_ok=True)
        wanted = {r["uid"]: r for r in group["rules"]}
        if have is not None:
            rules = have.get("rules")
            if not isinstance(rules, list) or not all(isinstance(r, dict) for r in rules) \
                    or have.get("folderUid") != FOLDER_UID or have.get("title") != group["title"] \
                    or have.get("interval") != group["interval"] \
                    or len(rules) != len(wanted) or {r.get("uid") for r in rules} != set(wanted):
                raise ConfigError("cannot verify alert group ownership; nothing changed")
        unchanged = have is not None
        for uid, rule in wanted.items():
            # Detect a UID already owned by another folder/group even if this group is absent.
            existing = g.call("GET", f"/api/v1/provisioning/alert-rules/{uid}", missing_ok=True)
            if existing is None:
                if have is not None:
                    raise ConfigError("alert group changed during preflight; nothing changed")
                unchanged = False
                continue
            routing = existing.get("notification_settings")
            extra = set(existing) - set(rule) - {"id", "orgID", "updated", "provenance", "folderUID", "ruleGroup",
                                                "notification_settings", "keep_firing_for", "keepFiringFor", "record",
                                                "missingSeriesEvalsToResolve"}
            ownership_keys = tuple(k for k in rule if k != "isPaused")
            if have is None or existing.get("folderUID") != FOLDER_UID or existing.get("ruleGroup") != group["title"] \
                    or not same(with_query_defaults(existing), with_query_defaults(rule), ownership_keys) \
                    or routing not in (None, EMAIL_NOTIFICATION) \
                    or extra or existing.get("record") or existing.get("missingSeriesEvalsToResolve") \
                    or existing.get("keep_firing_for") not in (None, "0s", 0) \
                    or existing.get("keepFiringFor") not in (None, "0s", 0):
                raise ConfigError(f"cannot verify alert routing ownership for {uid}; nothing changed")
            if routing != EMAIL_NOTIFICATION or existing.get("isPaused") != rule.get("isPaused"):
                unchanged = False
        if not unchanged:
            body = {**group, "rules": [{**r, "folderUID": FOLDER_UID, "ruleGroup": group["title"],
                                       "notification_settings": dict(EMAIL_NOTIFICATION)} for r in group["rules"]]}
            changes.append((f"set email receiver on managed alert rules {group['title']} ({len(group['rules'])})",
                            lambda p=path, b=body: g.call("PUT", p, b)))
    for label, action in changes:
        run.change(label, action)


# ---------------------------------------------------------------- Cloudflare

def _load_cloudflare():
    spec = importlib.util.spec_from_file_location("cloudflare_setup", HERE.parent / "cloudflare_setup.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["cloudflare_setup"] = module
    spec.loader.exec_module(module)
    return module


def provision_cloudflare(cf, cloudflare_setup, env: dict[str, str], run: Run) -> None:
    account = env.get("CLOUDFLARE_ACCOUNT_ID", "")
    if not account:
        raise ConfigError("CLOUDFLARE_ACCOUNT_ID is not set")
    base = f"/accounts/{account}/alerting/v3"
    mechanisms: dict[str, list[dict]] = {"email": [{"id": e.strip()} for e in env["ALERT_EMAIL"].split(";") if e.strip()]}
    url = env.get("CLOUDFLARE_ALERT_WEBHOOK_URL", "")
    if url:
        if not re.fullmatch(r"https://\S+", url):
            raise ConfigError("CLOUDFLARE_ALERT_WEBHOOK_URL must be an https URL")
        hooks = [h for h in (cf.call("GET", f"{base}/destinations/webhooks") or []) if h.get("name") == CF_WEBHOOK]
        body = {"name": CF_WEBHOOK, "url": url}
        if hooks:
            hook_id = hooks[0]["id"]
            if hooks[0].get("url") != url:
                run.change("update Cloudflare webhook to Grafana IRM",
                           lambda: cf.call("PUT", f"{base}/destinations/webhooks/{hook_id}", body))
        else:
            made = run.change("create Cloudflare webhook to Grafana IRM",
                              lambda: cf.call("POST", f"{base}/destinations/webhooks", body))
            hook_id = (made or {}).get("id", "planned-webhook")
        mechanisms["webhooks"] = [{"id": hook_id}]
    names = {cloudflare_setup.tunnel_name(role) for role in cloudflare_setup.ROLES}
    pools = sorted(p["id"] for p in (cf.call("GET", f"/accounts/{account}/load_balancers/pools") or [])
                   if p.get("name") in names)
    if len(pools) != len(names):
        raise SystemExit("the server pools do not exist yet: run server-release op=cloudflare-apply first")
    want = {"name": CF_POLICY, "enabled": True, "alert_type": "load_balancing_health_alert",
            "description": "Server pool or endpoint health changed (same destinations as Grafana alerts)",
            "mechanisms": mechanisms,
            "filters": {"pool_id": pools, "new_health": ["Unhealthy", "Healthy"], "event_source": ["pool", "origin"]}}
    found = [p for p in (cf.call("GET", f"{base}/policies") or []) if p.get("name") == CF_POLICY]
    if not found:
        run.change("create Cloudflare load balancing health notification", lambda: cf.call("POST", f"{base}/policies", want))
        return
    have = found[0]
    have_filters = {k: sorted(v) for k, v in (have.get("filters") or {}).items() if k in want["filters"]}
    have_mech = {k: sorted(str(m.get("id")) for m in v) for k, v in (have.get("mechanisms") or {}).items() if v}
    want_mech = {k: sorted(str(m["id"]) for m in v) for k, v in mechanisms.items()}
    if have_filters != {k: sorted(v) for k, v in want["filters"].items()} or have_mech != want_mech \
            or have.get("enabled") is not True or have.get("alert_type") != want["alert_type"]:
        run.change("update Cloudflare load balancing health notification",
                   lambda: cf.call("PUT", f"{base}/policies/{have['id']}", want))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["check", "plan", "apply"])
    parser.add_argument("--grafana-only", action="store_true",
                        help="skip Cloudflare Load Balancing health notification (single-server no-LB layouts)")
    parser.add_argument("--email-only", action="store_true",
                        help="dedicated email receiver on managed rules only; requires --grafana-only")
    args = parser.parse_args(argv)
    if args.email_only and not args.grafana_only:
        parser.error("--email-only requires --grafana-only")
    if args.command == "check":
        print("monitoring files are valid: " + ", ".join(check(load_dashboards(), load_alerts())))
        return 0
    env = dict(os.environ)
    run = Run(apply=args.command == "apply")
    provisioner = provision_grafana_email if args.email_only else provision_grafana
    provisioner(Grafana(env.get("GRAFANA_CLOUD_STACK_URL", ""), env.get("GRAFANA_CLOUD_TOKEN", "")), env, run)
    if not args.grafana_only:
        cloudflare_setup = _load_cloudflare()
        provision_cloudflare(cloudflare_setup.Cloudflare(env.get("CLOUDFLARE_API_TOKEN", "")), cloudflare_setup, env, run)
    verb = "changed" if run.apply else "would change"
    unchanged = "Grafana Cloud already matches." if args.grafana_only else "Grafana Cloud and Cloudflare already match."
    print("\n".join(f"{verb}: {c}" for c in run.changes) if run.changes else unchanged)
    return 0


if __name__ == "__main__":
    sys.exit(main())
