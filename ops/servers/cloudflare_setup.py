#!/usr/bin/env python3
"""Cloudflare Tunnel and Load Balancing for the two servers (founder, 25 Nov 2026).

Idempotent: every run converges Cloudflare on the plan below and changes nothing that
already matches. Settings by name only: CLOUDFLARE_API_TOKEN (secret), CLOUDFLARE_ACCOUNT_ID
and CLOUDFLARE_ZONE_ID (variables), SERVER_DOMAIN (variable, default tervory.com).
The token needs: Account > Cloudflare Tunnel: Edit, Account > Load Balancing: Monitors and
Pools: Edit, Account > Access: Apps and Policies: Edit, Zone > Load Balancers: Edit, Zone > DNS: Edit.

The plan:
  tunnels     tervory-server-a and tervory-server-b, configured from Cloudflare (remotely
              managed): cloudflared on each server only needs its tunnel token, which the
              release workflow reads from the API at release time and puts in that server's
              encrypted settings. No token is ever printed or stored in the repository.
  ingress     the same routes in both tunnels: the Workspace hosts to workspace:3000 (never
              /admin or /internal), mcp to mcp:8000, Rig's public widget/store paths to
              agent-rig:8000, Tank's /v1/developer and /v1/vouch on tank.<domain> (developer
              keys), Tank's /health only on health-<role> (that server's tunnel alone,
              for the release), the server's combined health on health.<domain> (server-health:
              ok only while Tank, the Workspace, MCP and Rig all are), everything else 404.
  za          za.<domain> (founder, 7 Dec 2026: ZA moves onto these servers on server day) to the
              ZA stack's own Tank, za-tank:8000 (compose profile za), never /admin or /internal;
              load-balanced like the other public hosts. It moves off Hostinger with them.
  Workspace   app.<domain> is the Workspace Worker's Custom Domain. The worker calls tank-api
              through the two tunnels and presents its one Access service token.
  health DNS  health-a and health-b point straight at their own tunnel, so the deploy can
              watch one server at a time.
  monitor     HTTPS GET /health with Host health.<domain>, expects 200 and "ok":true
              (server-health answers it only while every backend a public host reaches is
              healthy; Tank's part needs a database round trip).
  pools       one per server (one tunnel endpoint each), so the load balancer can prefer a.
  balancers   one per public host, both pools; steering "off" = server a while it is healthy,
              server b the moment it is not (failover). Session affinity is off.
              STEERING=random spreads traffic over both once the rooms keep no files locally.
  gpu         only when TERVOR_GPU_SERVER is true: tunnel tervory-server-gpu (health-gpu.<domain>
              /health to the GPU health service; tervor-gpu.<domain> to vLLM's chat, completion
              and model-list paths only, never its adapter admin paths), their DNS, and a
              Cloudflare Access application on tervor-gpu.<domain> that admits service tokens
              only (servers a and b relay LiteLLM's calls with one). No load balancer: the GPU
              is a rung behind LiteLLM, not a public host. This needs the token permission
              Account > Access: Apps and Policies: Edit as well.

  cloudflare_setup.py plan     print what would change (no writes)
  cloudflare_setup.py apply    make the changes
  ... --tunnels-only           the tunnels, their routes and the health-<role> DNS only: no monitor,
                               pool or load balancer, so no public host moves yet (server day: the
                               first release needs the tunnels; the public hosts move once both
                               servers report healthy, with the founder's DNS approval)
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Callable

API = "https://api.cloudflare.com/client/v4"
ROLES = ("a", "b")
LAYOUT = Path(__file__).with_name("layout.json")


def layout_servers(path: Path = LAYOUT) -> tuple[str, ...]:
    """The servers in ops/servers/layout.json (release.load_layout checks its shape): only these
    get a tunnel and a pool. The slim zinzan layout (founder, 9 Dec 2026) is server a alone."""
    if not path.exists():
        return ROLES
    servers = tuple(json.loads(path.read_text()).get("servers") or ())
    if not servers or any(role not in ROLES for role in servers):
        raise SystemExit("layout.json: servers must be a subset of a, b")
    return servers
WORKSPACE_HOSTS = ("base", "tiger", "market-lab", "tisan", "radix", "skala", "tank", "zenas",
                   "autumbra", "protect", "opli", "window", "mobile")
RIG_PATHS = r"^/(v1/rig|widget|3d|page|product|v5|storage)(/.*)?$|^/(cn-classic|house|health)$"
BLOCKED_PATHS = r"^/(admin|internal)(/.*)?$"
# Tank for developers and Vouch take outside calls with a developer key (Tank #1363, #1364), and
# the Trigger News Shopify app calls with its shop key, so tank.<domain> passes just these to Tank. Their admin routes still need the Workspace's
# service key, which only the Workspace holds; everything else on the host stays the Workspace.
# The release's engine live proof (engine_live_proof.py) starts and reads its runs here too: those two
# routes answer 404 to anything but the exact Workspace service key. Without them the POST reached the
# Workspace, which refused it with HTTP 403 (release run 49197997730, 14 Dec 2026).
DEVELOPER_PATHS = (r"^/v1/(developer|vouch|trigger/shopify)(/.*)?$"
                   r"|^/v1/engine/(live-proof|side-by-side)/runs(/[0-9a-f-]{36})?$"
                   # The Zin.Zan Worker's own calls (signed zinzan-edge assertion with nonces).
                   r"|^/v1/agents/zinzan/(grants|private-playback|channel|shopper/verify)$"
                   # TNGO's server (ZINZAN_TNGO_SERVICE_TOKEN): channel binding and film-shopper grants.
                   r"|^/v1/services/tngo/zinzan/(binding|bind|unbind|shopper)$"
                   # The Zin.Zan admin's channel link code, forwarded with the store admin's signed assertion.
                   r"|^/v1/access/zinzan/channel(/link)?$")


GPU_PATHS = r"^/v1/(chat/completions|completions|models)$"
ACCESS_APP = "tervory-gpu"
TANK_ACCESS_APP = "tervory-tank-api"
WORKSPACE_WORKER = "tervory-workspace-edge"


def tunnel_name(role: str) -> str:
    return f"tervory-server-{role}"


def gpu_host(domain: str) -> str:
    return f"tervor-gpu.{domain}"


def gpu_ingress(domain: str) -> list[dict]:
    """The GPU server routes its health and vLLM's serving paths; vLLM's admin paths are 404."""
    return [
        {"hostname": f"health-gpu.{domain}", "path": "^/health$", "service": "http://gpu-health:8081"},
        {"hostname": gpu_host(domain), "path": GPU_PATHS, "service": "http://tervor-vllm:8000"},
        {"service": "http_status:404"},
    ]


def access_app(domain: str) -> dict:
    return {"name": ACCESS_APP, "domain": gpu_host(domain), "type": "self_hosted", "session_duration": "24h",
            "app_launcher_visible": False}


ACCESS_POLICY = {"name": "service tokens only", "decision": "non_identity",
                 "include": [{"any_valid_service_token": {}}], "precedence": 1}


def ingress(role: str, domain: str) -> list[dict]:
    if role == "gpu":
        return gpu_ingress(domain)
    auth = f"auth.{domain}"
    rules: list[dict] = [
        {"hostname": auth, "path": "^/debug(/.*)?$", "service": "http_status:404"},
        {"hostname": auth, "path": "^/$", "service": "http://server-health:8081"},
        {"hostname": auth, "path": "^/ui/v2/login(/.*)?$", "service": "http://trigger-signin-login:3000"},
        {"hostname": auth, "service": "http://trigger-signin-api:8080"},
        {"hostname": f"health-{role}.{domain}", "path": "^/health$", "service": "http://tank:8000"},
        {"hostname": f"health.{domain}", "path": "^/health$", "service": "http://server-health:8081"},
        {"hostname": f"rig.{domain}", "path": RIG_PATHS, "service": "http://agent-rig:8000"},
    ]
    for host in (f"{name}.{domain}" for name in (*WORKSPACE_HOSTS, "rig", "mcp")):
        rules.append({"hostname": host, "path": BLOCKED_PATHS, "service": "http_status:404"})
    rules.extend([
        {"hostname": f"za.{domain}", "path": BLOCKED_PATHS, "service": "http_status:404"},
        {"hostname": f"za.{domain}", "service": "http://za-tank:8000"},
        {"hostname": f"tank-api.{domain}", "path": BLOCKED_PATHS, "service": "http_status:404"},
        {"hostname": f"tank-api.{domain}", "service": "http://tank:8000"},
        {"hostname": f"tank.{domain}", "path": DEVELOPER_PATHS, "service": "http://tank:8000"},
    ])
    rules.append({"hostname": f"mcp.{domain}", "service": "http://mcp:8000"})
    for host in (f"{name}.{domain}" for name in (*WORKSPACE_HOSTS, "rig")):
        rules.append({"hostname": host, "service": "http://workspace:3000"})
    if role == "a":
        # The forge (our own git + CI, 15 Dec 2026) runs on server a only; git.<domain> is a DNS
        # record to this tunnel, not a load-balanced host. Forgejo does its own sign-in.
        rules.append({"hostname": f"git.{domain}", "service": "http://forgejo:3000"})
    rules.append({"service": "http_status:404"})
    return rules


def public_hosts(domain: str) -> list[str]:
    return [f"{name}.{domain}" for name in (*WORKSPACE_HOSTS, "rig", "mcp", "auth", "za")]


def monitor_body(domain: str) -> dict:
    return {"type": "https", "method": "GET", "path": "/health", "port": 443, "expected_codes": "200",
            "expected_body": '"ok":true', "interval": 60, "retries": 2, "timeout": 5,
            "follow_redirects": False, "allow_insecure": False,
            "header": {"Host": [f"health.{domain}"]}, "description": "tervory-servers Tank health"}


class Cloudflare:
    def __init__(self, token: str, *, opener: Callable = urllib.request.urlopen) -> None:
        if not token:
            raise SystemExit("CLOUDFLARE_API_TOKEN is not set")
        self.token, self.opener = token, opener

    def call(self, method: str, path: str, body: dict | None = None) -> object:
        data = self._page(method, path, body)
        result = data.get("result")
        if method == "GET" and isinstance(result, list):
            pages = (data.get("result_info") or {}).get("total_pages", 1)
            for page in range(2, pages + 1):
                separator = "&" if "?" in path else "?"
                result.extend(self._page("GET", f"{path}{separator}page={page}", None)["result"])
        return result

    def _page(self, method: str, path: str, body: dict | None) -> dict:
        request = urllib.request.Request(API + path, method=method,
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={"Authorization": f"Bearer {self.token}",
                                                  "Content-Type": "application/json"})
        try:
            with self.opener(request, timeout=30) as response:
                data = json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as error:
            raise SystemExit(f"Cloudflare {method} {path.split('?')[0]} answered {error.code}") from None
        if not data.get("success", False):
            codes = [e.get("code") for e in data.get("errors") or []]
            raise SystemExit(f"Cloudflare {method} {path.split('?')[0]} failed: codes {codes}")
        return data


class Plan:
    """Collects the writes; apply=False only records them."""

    def __init__(self, cf: Cloudflare, account: str, zone: str, domain: str, *, apply: bool,
                 steering: str = "off", gpu: bool = False, balancers: bool = True,
                 tank_app: str = TANK_ACCESS_APP, tank_token_id: str = "",
                 servers: tuple[str, ...] | None = None) -> None:
        if steering not in {"off", "random"}:
            raise SystemExit("STEERING must be off (failover) or random")
        self.cf, self.account, self.zone, self.domain, self.apply = cf, account, zone, domain, apply
        self.steering, self.gpu, self.balancers = steering, gpu, balancers
        self.tank_app = tank_app
        self.tank_token_id = tank_token_id
        self.servers = servers if servers is not None else layout_servers()
        self.changes: list[str] = []

    def write(self, label: str, method: str, path: str, body: dict | None = None) -> object:
        self.changes.append(label)
        if not self.apply:
            return {"id": f"planned-{len(self.changes)}"}
        return self.cf.call(method, path, body)

    def tunnel(self, role: str) -> str:
        name = tunnel_name(role)
        query = urllib.parse.urlencode({"name": name, "is_deleted": "false"})
        found = self.cf.call("GET", f"/accounts/{self.account}/cfd_tunnel?{query}") or []
        if found:
            tunnel_id = found[0]["id"]
        else:
            tunnel_id = self.write(f"create tunnel {name}", "POST", f"/accounts/{self.account}/cfd_tunnel",
                                   {"name": name, "config_src": "cloudflare"})["id"]
        want = {"config": {"ingress": ingress(role, self.domain)}}
        if not str(tunnel_id).startswith("planned-"):
            have = self.cf.call("GET", f"/accounts/{self.account}/cfd_tunnel/{tunnel_id}/configurations") or {}
            if (have.get("config") or {}).get("ingress") == want["config"]["ingress"]:
                return tunnel_id
        self.write(f"set routes of {name}", "PUT", f"/accounts/{self.account}/cfd_tunnel/{tunnel_id}/configurations", want)
        return tunnel_id

    def health_dns(self, role: str, tunnel_id: str, name: str = "") -> None:
        name = name or f"health-{role}.{self.domain}"
        want = {"type": "CNAME", "name": name, "content": f"{tunnel_id}.cfargotunnel.com", "proxied": True, "ttl": 1}
        found = self.cf.call("GET", f"/zones/{self.zone}/dns_records?" + urllib.parse.urlencode({"name": name})) or []
        if found and all(found[0].get(k) == v for k, v in want.items() if k != "ttl"):
            return
        if found:
            self.write(f"point {name} at its tunnel", "PUT", f"/zones/{self.zone}/dns_records/{found[0]['id']}", want)
        else:
            self.write(f"create {name}", "POST", f"/zones/{self.zone}/dns_records", want)

    def converge(self, label: str, list_path: str, key: str, value: str, want: dict) -> str:
        found = [item for item in (self.cf.call("GET", list_path) or []) if item.get(key) == value]
        if found:
            current = found[0]
            if all(current.get(k) == v for k, v in want.items()):
                return current["id"]
            self.write(f"update {label}", "PUT", f"{list_path}/{current['id']}", want)
            return current["id"]
        return self.write(f"create {label}", "POST", list_path, want)["id"]

    def tank_access(self) -> None:
        # Attach the one Service Auth policy atomically, before publishing either tunnel route.
        host = f"tank-api.{self.domain}"
        token = self.tank_token_id
        if token or self.apply:
            try:
                token = str(uuid.UUID(token))
            except ValueError:
                raise SystemExit("TANK_ACCESS_SERVICE_TOKEN_ID must be the server-day token UUID") from None
        access = f"/accounts/{self.account}/access"
        apps = f"{access}/apps"
        matches = []
        for app in self.cf.call("GET", apps) or []:
            domains = {app.get("domain", ""), *(app.get("self_hosted_domains") or [])}
            domains.update(d.get("uri", "") for d in app.get("destinations") or [])
            if any(domain.startswith(host + "/") for domain in domains):
                raise SystemExit(f"Review the path-specific Access application on {host} before publishing")
            if host in domains:
                if app.get("type") != "self_hosted" or domains - {host, ""} or matches:
                    raise SystemExit(f"Ambiguous Access ownership for {host}")
                matches.append(app)
        policy_name = f"{WORKSPACE_WORKER} to {host}"
        policy = self.converge(f"Service Auth policy for {host}", f"{access}/policies", "name", policy_name,
                               {"name": policy_name, "decision": "non_identity", "require": [], "exclude": [],
                                "include": [{"service_token": {"token_id": token or "TANK_ACCESS_SERVICE_TOKEN_ID"}}]})
        want = {"type": "self_hosted", "name": self.tank_app, "domain": host, "app_launcher_visible": False,
                "policies": [{"id": policy, "precedence": 1}]}
        if matches:
            app = matches[0]
            attached = [(p.get("id"), p.get("precedence")) for p in app.get("policies") or []]
            if attached == [(policy, 1)] and all(app.get(k) == v for k, v in want.items() if k != "policies"):
                return
            self.write(f"restrict {host} to its Workspace token", "PUT", f"{apps}/{app['id']}", want)
        else:
            self.write(f"create Access application {host} with its Workspace token", "POST", apps, want)

    def retire_workspace_balancer(self) -> None:
        path = f"/zones/{self.zone}/load_balancers"
        host = f"app.{self.domain}"
        for balancer in self.cf.call("GET", path) or []:
            if balancer.get("name") == host:
                self.write(f"remove obsolete load balancer {host}", "DELETE", f"{path}/{balancer['id']}")

    def run(self) -> list[str]:
        self.tank_access()
        tunnels = {role: self.tunnel(role) for role in self.servers}
        for role, tunnel_id in tunnels.items():
            self.health_dns(role, tunnel_id)
        if not self.balancers:
            if self.gpu:
                self.gpu_server()
            return self.changes
        monitors = f"/accounts/{self.account}/load_balancers/monitors"
        monitor = self.converge("health monitor", monitors, "description", "tervory-servers Tank health",
                                monitor_body(self.domain))
        pools = {}
        for role, tunnel_id in tunnels.items():
            pools[role] = self.converge(
                f"pool {tunnel_name(role)}", f"/accounts/{self.account}/load_balancers/pools", "name",
                tunnel_name(role),
                {"name": tunnel_name(role), "enabled": True, "minimum_origins": 1, "monitor": monitor,
                 "origins": [{"name": f"server-{role}", "address": f"{tunnel_id}.cfargotunnel.com",
                              "enabled": True, "weight": 1}]})
        for host in (*public_hosts(self.domain), f"tank-api.{self.domain}"):
            self.converge(f"load balancer {host}", f"/zones/{self.zone}/load_balancers", "name", host,
                          {"name": host, "default_pools": [pools[role] for role in self.servers],
                           "fallback_pool": pools[self.servers[-1]],
                           "proxied": True, "steering_policy": self.steering, "session_affinity": "none",
                           "enabled": True})
        self.retire_workspace_balancer()
        if self.gpu:
            self.gpu_server()
        return self.changes

    def gpu_server(self) -> None:
        tunnel_id = self.tunnel("gpu")
        self.health_dns("gpu", tunnel_id)
        self.health_dns("gpu", tunnel_id, name=gpu_host(self.domain))
        apps = f"/accounts/{self.account}/access/apps"
        app = self.converge(f"Access application {gpu_host(self.domain)}", apps, "name", ACCESS_APP,
                            access_app(self.domain))
        if str(app).startswith("planned-"):
            self.changes.append(f"set Access policy of {ACCESS_APP}: service tokens only")
            return
        self.converge(f"Access policy of {ACCESS_APP}", f"{apps}/{app}/policies", "name", ACCESS_POLICY["name"],
                      ACCESS_POLICY)


def set_pool_enabled(cf: Cloudflare, account: str, role: str, enabled: bool, *, missing_ok: bool = False) -> bool:
    """Take one server out of the load balancers (or back in) while it updates. With missing_ok,
    a server whose pool does not exist yet (tunnels only, before the public hosts move) is in no
    load balancer, so there is nothing to change: False."""
    pools = [p for p in (cf.call("GET", f"/accounts/{account}/load_balancers/pools") or [])
             if p.get("name") == tunnel_name(role)]
    if not pools:
        if missing_ok:
            return False
        raise SystemExit(f"pool {tunnel_name(role)} does not exist yet: run the cloudflare step first")
    cf.call("PATCH", f"/accounts/{account}/load_balancers/pools/{pools[0]['id']}", {"enabled": enabled})
    return True


def tunnel_token(cf: Cloudflare, account: str, role: str) -> str:
    """This server's tunnel token, for the release workflow only (never printed)."""
    query = urllib.parse.urlencode({"name": tunnel_name(role), "is_deleted": "false"})
    found = cf.call("GET", f"/accounts/{account}/cfd_tunnel?{query}") or []
    if not found:
        raise SystemExit(f"tunnel {tunnel_name(role)} does not exist yet: run the cloudflare step first")
    token = cf.call("GET", f"/accounts/{account}/cfd_tunnel/{found[0]['id']}/token")
    if not isinstance(token, str) or len(token) < 40:
        raise SystemExit(f"tunnel {tunnel_name(role)} returned no token")
    return token


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cloudflare Tunnel and Load Balancing for the servers")
    parser.add_argument("command", choices=["plan", "apply"])
    parser.add_argument("--tunnels-only", action="store_true", help="no monitor, pools or load balancers")
    args = parser.parse_args(argv)
    account, zone = os.environ.get("CLOUDFLARE_ACCOUNT_ID", ""), os.environ.get("CLOUDFLARE_ZONE_ID", "")
    if not account or not zone:
        raise SystemExit("CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_ZONE_ID must be set")
    plan = Plan(Cloudflare(os.environ.get("CLOUDFLARE_API_TOKEN", "")), account, zone,
                os.environ.get("SERVER_DOMAIN") or "tervory.com", apply=args.command == "apply",
                tank_app=os.environ.get("TANK_ACCESS_APP_NAME") or TANK_ACCESS_APP,
                tank_token_id=os.environ.get("TANK_ACCESS_SERVICE_TOKEN_ID", ""),
                steering=os.environ.get("STEERING") or "off", gpu=os.environ.get("TERVOR_GPU_SERVER") == "true",
                balancers=not args.tunnels_only)
    print(f"auth.{plan.domain} -> Trigger sign-in on both server tunnels")
    changes = plan.run()
    print(f"app.{plan.domain} owner: {WORKSPACE_WORKER} (Workers Custom Domain)")
    print(f"TANK_URL_US=https://tank-api.{plan.domain} through both server tunnels. "
          f"Access application {plan.tank_app} admits only TANK_ACCESS_SERVICE_TOKEN_ID.")
    print("Worker request headers: CF-Access-Client-Id from TANK_ACCESS_CLIENT_ID and "
          "CF-Access-Client-Secret from TANK_ACCESS_CLIENT_SECRET. Preserve Tank authentication headers.")
    print("\n".join(changes) if changes else "Cloudflare already matches the plan.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
