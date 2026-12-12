"""Monitoring for the new servers (ops/servers/monitoring): Grafana Cloud, off our servers.

  - the log scrub: every expression of the Alloy config's loki.process "scrub" block, run over
    the sample lines in tests/servers/scrub_cases.py (secrets and Authorization headers gone,
    ordinary text kept). CI also sends the same lines through a real Alloy into a real Loki
    (tests/servers/alloy_e2e.sh);
  - the metrics writer against a fake /proc, cgroup tree, Docker and updater state;
  - dashboards and alert rules: shape (provision.py check), every PromQL query parsed, and
    every series they use is one the writer, the probes or Alloy actually send;
  - provisioning against a fake Grafana Cloud and Cloudflare: what is sent, a second run
    changes nothing, and no secret value is ever printed.
"""
from __future__ import annotations

import importlib.util
import copy
import io
import json
import re
import subprocess
import sys
import urllib.error
from pathlib import Path

import promql_parser
import pytest

ROOT = Path(__file__).resolve().parents[1]
MONITORING = ROOT / "ops/servers/monitoring"



def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


metrics = _load("servers_host_metrics", MONITORING / "host_metrics.py")
provision = _load("servers_provision", MONITORING / "provision.py")
CASES = _load("servers_scrub_cases", ROOT / "tests/servers/scrub_cases.py").CASES
CONFIG = (MONITORING / "config.alloy").read_text()


# ---------------------------------------------------------------- the scrub

def block(text: str, header: str) -> str:
    start = text.index(header)
    depth, i = 0, text.index("{", start)
    for j in range(i, len(text)):
        depth += {"{": 1, "}": -1}.get(text[j], 0) if not _in_string(text, i, j) else 0
        if depth == 0:
            return text[i:j + 1]
    raise AssertionError(f"{header} is not closed")


def _in_string(text: str, start: int, pos: int) -> bool:
    quoted, escaped = False, False
    for ch in text[start:pos]:
        if escaped:
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == '"':
            quoted = not quoted
    return quoted


def scrub_stages() -> list[tuple[str, str]]:
    """(expression, replace) of every stage.replace in loki.process "scrub", in order."""
    body = block(CONFIG, 'loki.process "scrub"')
    stages = re.findall(r'stage\.replace \{\s*expression = ("(?:[^"\\]|\\.)*")\s*replace\s*= ("(?:[^"\\]|\\.)*")\s*\}', body)
    return [(json.loads(e), json.loads(r)) for e, r in stages]  # Alloy strings use JSON's escapes


def alloy_replace(line: str, expression: str, replace: str) -> str:
    """Alloy's stage.replace: every capture group of every match becomes `replace`."""
    rx = re.compile(expression)
    out, last = [], 0
    for match in rx.finditer(line):
        for group in range(1, (rx.groups or 0) + 1):
            start, end = match.span(group)
            if start < 0 or start < last:
                continue
            out += [line[last:start], replace]
            last = end
    return "".join(out) + line[last:]


def scrub(line: str) -> str:
    for expression, replace in scrub_stages():
        line = alloy_replace(line, expression, replace)
    return line


def test_scrub_has_every_stage_and_the_lines_leave_through_it():
    assert len(scrub_stages()) >= 8
    assert all(replace == "<redacted>" for _, replace in scrub_stages())
    journal = block(CONFIG, 'loki.source.journal "host"')
    assert "forward_to    = [loki.process.scrub.receiver]" in journal, "the journal only feeds the scrub"
    assert "forward_to = [loki.write.cloud.receiver]" in block(CONFIG, 'loki.process "scrub"')
    assert CONFIG.count("loki.write.cloud.receiver") == 1, "nothing else writes to Grafana Cloud"


@pytest.mark.parametrize("case", CASES, ids=[c["line"][:40] for c in CASES])
def test_scrub_removes_secrets_and_authorization_headers(case):
    out = scrub(case["line"])
    for secret in case["secrets"]:
        assert secret not in out, f"leaked: {out}"
    for kept in case["keep"]:
        assert kept in out, f"over-scrubbed: {out}"
    if case["secrets"]:
        assert "<redacted>" in out
    else:
        assert out == case["line"], "a line without secrets is not changed"


def test_settings_reach_alloy_by_name_only():
    names = set(re.findall(r'sys\.env\("([A-Z_]+)"\)', CONFIG))
    assert names == {"SERVER_ROLE", "RELEASE_SHA", "GRAFANA_CLOUD_PROM_URL", "GRAFANA_CLOUD_PROM_USER",
                     "GRAFANA_CLOUD_LOKI_URL", "GRAFANA_CLOUD_LOKI_USER", "GRAFANA_CLOUD_ALLOY_TOKEN"}
    assert not re.search(r"https?://[a-z0-9.-]*grafana\.net", CONFIG), "no stack address in the repository"


# ---------------------------------------------------------------- the metrics writer

STAT = """cpu  1000 10 500 80000 20 0 5 0 0 0
cpu0 500 5 250 40000 10 0 2 0 0 0
cpu1 500 5 250 40000 10 0 3 0 0 0
btime 1764000000
"""
MEMINFO = "MemTotal:       65536000 kB\nMemAvailable:   32768000 kB\nSwapTotal:       8388608 kB\nSwapFree:        8388608 kB\n"
NETDEV = """Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: 100 1 0 0 0 0 0 0 100 1 0 0 0 0 0 0
enp5s0: 5000 10 0 0 0 0 0 0 7000 12 0 0 0 0 0 0
docker0: 99 1 0 0 0 0 0 0 99 1 0 0 0 0 0 0
vethabc123: 88 1 0 0 0 0 0 0 88 1 0 0 0 0 0 0
"""
TANK_ID, ROLES_ID, BAD_ID = "a" * 64, "b" * 64, "c" * 64


def fake_host(tmp_path: Path, *, docker_fails: bool = False):
    proc, cg = tmp_path / "proc", tmp_path / "cgroup"
    (proc / "net").mkdir(parents=True)
    (proc / "stat").write_text(STAT)
    (proc / "meminfo").write_text(MEMINFO)
    (proc / "loadavg").write_text("0.50 0.40 0.30 1/200 999\n")
    (proc / "net/dev").write_text(NETDEV)
    (proc / "4242/net").mkdir(parents=True)
    (proc / "4242/cgroup").write_text(f"0::/system.slice/docker-{TANK_ID}.scope\n")
    (proc / "4242/net/dev").write_text("\n".join(NETDEV.splitlines()[:4]).replace("enp5s0", "eth0") + "\n")
    folder = cg / f"system.slice/docker-{TANK_ID}.scope"
    folder.mkdir(parents=True)
    (folder / "memory.current").write_text("1073741824\n")
    (folder / "memory.max").write_text("8589934592\n")
    (folder / "cpu.stat").write_text("usage_usec 12500000\nuser_usec 1\n")
    (folder / "cpu.max").write_text("400000 100000\n")
    (folder / "memory.events").write_text("low 0\nhigh 0\nmax 0\noom 1\noom_kill 1\n")
    state = tmp_path / "state.json"
    digest = "d" * 64
    (tmp_path / "releases" / digest).mkdir(parents=True)
    (tmp_path / "releases" / digest / "release.json").write_text(json.dumps({"sha": "e" * 40}))
    state.write_text(json.dumps({"current": digest, "previous": "", "failed": ["f" * 64], "status": "applied",
                                 "at": 1764000100.0, "rollbacks": 1, "rolled_back_at": 1764000050.0}))
    containers = [
        {"Id": TANK_ID, "RestartCount": 2,
         "Config": {"Image": "ghcr.io/tervory-ai/tervory-tank/main-tank:" + "e" * 40 + "@sha256:" + "1" * 64,
                    "Labels": {"com.docker.compose.service": "tank", "com.docker.compose.project": "tervory"},
                    "Env": ["POSTGRES_PASSWORD=dummy-must-never-be-read"]},
         "State": {"Status": "running", "Pid": 4242, "OOMKilled": False, "Health": {"Status": "healthy"}},
         "HostConfig": {"Memory": 8589934592, "NanoCpus": 4000000000}},
        {"Id": ROLES_ID, "RestartCount": 0,
         "Config": {"Image": "ghcr.io/tervory-ai/tervory-tank/main-agent-roles:" + "e" * 40,
                    "Labels": {"com.docker.compose.service": "agent-roles", "tervory.oneshot": "true"}},
         "State": {"Status": "exited", "Pid": 0}, "HostConfig": {"Memory": 268435456, "NanoCpus": 500000000}},
        {"Id": BAD_ID, "RestartCount": 7,
         "Config": {"Image": "ghcr.io/tervory-ai/tervory-tank/main-litellm:" + "e" * 40,
                    "Labels": {"com.docker.compose.service": "litellm"}},
         "State": {"Status": "running", "Pid": 0, "OOMKilled": True, "Health": {"Status": "unhealthy"}},
         "HostConfig": {"Memory": 2147483648, "NanoCpus": 2000000000}},
    ]
    calls = []

    def docker(args):
        calls.append(args)
        if docker_fails:
            raise OSError("docker is not running")
        if args[0] == "ps":
            assert "label=com.docker.compose.project=tervory" in args
            return "\n".join(c["Id"] for c in containers) + "\n"
        assert args[0] == "inspect"
        return json.dumps([c for c in containers if c["Id"] in args[1:]])

    class Stat:
        def __init__(self, blocks, avail, fsid):
            self.f_blocks, self.f_bavail, self.f_frsize, self.f_fsid = blocks, avail, 4096, fsid

    disks = {"/": Stat(1000, 250, 1), "/var/lib/docker": Stat(1000, 250, 1)}
    host = metrics.Host(proc=proc, cgroup_root=cg, state=state, releases=tmp_path / "releases",
                        docker=docker, statvfs=lambda m: disks[m], clock=lambda: 1764000200.0, clock_ticks=100)
    return host, calls


def parse(text: str) -> dict[tuple[str, frozenset], float]:
    out = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        m = re.fullmatch(r'([a-z_]+)(?:\{(.*)\})? (\S+)', line)
        assert m, f"not Prometheus text format: {line}"
        labels = frozenset(re.findall(r'([a-z_]+)="((?:[^"\\]|\\.)*)"', m[2] or ""))
        key = (m[1], labels)
        assert key not in out, f"duplicate series {line}"
        out[key] = float(m[3])
    return out


def value(series, name, **labels):
    return series[(name, frozenset(labels.items()))]


def test_writer_reports_services_host_and_release(tmp_path):
    host, _ = fake_host(tmp_path)
    text = metrics.collect(host)
    s = parse(text)
    assert value(s, "tervory_container_healthy", service="tank") == 1
    assert value(s, "tervory_container_healthy", service="litellm") == 0, "unhealthy health check"
    assert ("tervory_container_healthy", frozenset({("service", "agent-roles")})) not in s, "one-shot jobs have no health"
    assert value(s, "tervory_container_restarts", service="litellm") == 7
    assert value(s, "tervory_container_oom_killed", service="litellm") == 1
    assert value(s, "tervory_container_memory_bytes", service="tank") == 1073741824
    assert value(s, "tervory_container_memory_limit_bytes", service="tank") == 8589934592
    assert value(s, "tervory_container_cpu_limit", service="tank") == 4
    assert value(s, "tervory_container_cpu_seconds_total", service="tank") == 12.5
    assert value(s, "tervory_container_oom_kills_total", service="tank") == 1
    assert value(s, "tervory_container_network_receive_bytes_total", service="tank") == 5000
    assert value(s, "tervory_container_memory_limit_bytes", service="litellm") == 2147483648, "cap from Docker when no cgroup"
    assert value(s, "tervory_container_info", service="tank", image_tag="e" * 40, oneshot="false", status="running") == 1
    assert value(s, "tervory_host_cpus") == 2
    assert value(s, "tervory_host_cpu_seconds_total", mode="idle") == 800
    assert value(s, "tervory_host_memory_total_bytes") == 65536000 * 1024
    assert value(s, "tervory_host_load", window="1m") == 0.5
    assert value(s, "tervory_host_network_receive_bytes_total", device="enp5s0") == 5000
    assert not [k for k in s if k[0].startswith("tervory_host_network") and dict(k[1]).get("device") in ("lo", "docker0", "vethabc123")]
    disks = [k for k in s if k[0] == "tervory_host_disk_size_bytes"]
    assert len(disks) == 1, "one filesystem is written once"
    assert value(s, "tervory_release_info", sha="e" * 40) == 1
    assert value(s, "tervory_release_status", status="applied") == 1
    assert value(s, "tervory_release_rollbacks_total") == 1
    assert value(s, "tervory_release_rollback_timestamp_seconds") == 1764000050
    assert value(s, "tervory_exporter_docker_up") == 1
    assert value(s, "tervory_exporter_last_run_timestamp_seconds") == 1764000200
    assert "dummy-must-never-be-read" not in text and "POSTGRES_PASSWORD" not in text, "no container environment"


def test_writer_still_writes_when_docker_does_not_answer(tmp_path):
    host, _ = fake_host(tmp_path, docker_fails=True)
    s = parse(metrics.collect(host))
    assert value(s, "tervory_exporter_docker_up") == 0
    assert value(s, "tervory_host_cpus") == 2
    assert not [k for k in s if k[0].startswith("tervory_container_")]


def test_writer_replaces_the_file_atomically(tmp_path):
    host, _ = fake_host(tmp_path)
    out = tmp_path / "out"
    target = metrics.write_atomically(out, metrics.collect(host))
    assert target == out / "tervory.prom" and oct(target.stat().st_mode & 0o777) == "0o644"
    assert [p.name for p in out.iterdir()] == ["tervory.prom"], "no temporary file left behind"


# ---------------------------------------------------------------- dashboards and alerts

def prom_queries():
    for name, board in provision.load_dashboards().items():
        for panel in board["panels"]:
            for target in panel.get("targets") or []:
                if (target.get("datasource") or {}).get("uid") == "${prom}":
                    yield f"{name}: {panel['title']}", target["expr"]
        for annotation in board["annotations"]["list"]:
            yield f"{name}: annotation {annotation['name']}", annotation["expr"]
    for group in provision.load_alerts():
        for rule in group["rules"]:
            for d in rule["data"]:
                if d["datasourceUid"] == "${PROM}":
                    yield f"alert {rule['uid']}", d["model"]["expr"]


def loki_queries():
    for name, board in provision.load_dashboards().items():
        for panel in board["panels"]:
            for target in panel.get("targets") or []:
                if (target.get("datasource") or {}).get("uid") == "${logs}":
                    yield f"{name}: {panel['title']}", target["expr"]
    for group in provision.load_alerts():
        for rule in group["rules"]:
            for d in rule["data"]:
                if d["datasourceUid"] == "${LOGS}":
                    yield f"alert {rule['uid']}", d["model"]["expr"]


def test_dashboards_and_alerts_pass_the_provisioning_check():
    summary = provision.check(provision.load_dashboards(), provision.load_alerts())
    assert summary == ["3 dashboards", "14 alert rules"]


@pytest.mark.parametrize("where,expr", list(prom_queries()))
def test_every_promql_query_parses(where, expr):
    promql_parser.parse(expr)


def kept_series() -> re.Pattern:
    keep = block(CONFIG, 'prometheus.relabel "keep"')
    return re.compile(json.loads(re.search(r'regex\s*= ("(?:[^"\\]|\\.)*")', keep)[1]))


def test_every_series_the_queries_use_is_sent():
    written = set(re.findall(r'"(tervory_[a-z_]+)"', (MONITORING / "host_metrics.py").read_text()))
    keep = kept_series()
    names = set()
    for where, expr in prom_queries():
        for name in re.findall(r"\b([a-z_]+_[a-z_]+)(?=\s*[{\[)]|\s*$|\s+(?:offset|/|-|\*|\+|<|>|and|or|unless))", expr):
            if name in {"absent_over_time", "count_over_time", "label_replace"} or name.endswith("_over_time"):
                continue
            names.add((where, name))
    assert names
    for where, name in names:
        assert keep.fullmatch(name), f"{where}: {name} is dropped by Alloy's keep rule"
        if name.startswith("tervory_"):
            assert name in written, f"{where}: tervory-metrics never writes {name}"


def test_log_queries_use_the_shipped_labels():
    for where, expr in loki_queries():
        assert expr.count("{") >= 1 and 'job="tervory/journal"' in expr, where
        assert expr.count("(") == expr.count(")"), f"{where}: unbalanced parentheses"
        for label in re.findall(r'[{,]\s*([a-z_]+)\s*=~?', expr):
            assert label in {"job", "service", "server"}, f"{where}: label {label} is never sent"


def test_alerts_cover_what_the_founder_asked_for():
    rules = {r["uid"]: r for g in provision.load_alerts() for r in g["rules"]}
    assert rules["tervory-service-unhealthy"]["for"] == "3m"
    assert ">= 10" in json.dumps(rules["tervory-error-rate-spike"]["data"])
    disk = json.dumps(rules["tervory-disk-over-80"]["data"])
    assert '"params": [0.8]' in disk
    assert '"params": [0.9]' in json.dumps(rules["tervory-memory-over-90"]["data"])
    backups = rules["tervory-backups-missing"]
    assert backups["data"][0]["relativeTimeRange"]["from"] == 26 * 3600 and "[26h]" in backups["data"][0]["model"]["expr"]
    assert backups["noDataState"] == "Alerting", "no backup line at all is the alert, not silence"
    for role in "ab":
        assert rules[f"tervory-server-down-{role}"]["noDataState"] == "Alerting"
    assert "tervory_release_rollback_timestamp_seconds" in json.dumps(rules["tervory-deploy-rolled-back"]["data"])


# ---------------------------------------------------------------- provisioning

class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeGrafana:
    """Just enough of Grafana Cloud's HTTP API, kept in memory."""

    def __init__(self, *, normalize_rules=False) -> None:
        self.folders, self.dashboards, self.contacts, self.groups = {}, {}, {}, {}
        self.normalize_rules = normalize_rules
        self.policy = {"receiver": "grafana-default-email"}
        self.writes: list[tuple[str, str, dict]] = []
        self.reads: list[str] = []
        self.version = "12.0.0"

    def __call__(self, request, timeout=30):
        assert request.full_url.startswith("https://tervory.grafana.net/")
        assert request.headers["Authorization"] == "Bearer grafana-token-value"
        path, method = request.full_url.split(".net", 1)[1], request.get_method()
        body = json.loads(request.data) if request.data else None
        if method != "GET":
            self.writes.append((method, path, body))
        else:
            self.reads.append(path)

        def answer(obj):
            return FakeResponse(json.dumps(obj).encode())

        def missing():
            raise urllib.error.HTTPError(request.full_url, 404, "not found", {}, io.BytesIO(b"{}"))

        if path == "/api/health":
            return answer({"version": self.version})
        if path == "/api/datasources":
            return answer([{"uid": "loki-uid", "type": "loki", "name": "grafanacloud-tervory-logs"},
                           {"uid": "prom-uid", "type": "prometheus", "name": "grafanacloud-tervory-prom"},
                           {"uid": "usage", "type": "prometheus", "name": "grafanacloud-usage"}])
        if path.startswith("/api/folders"):
            if method == "POST":
                self.folders[body["uid"]] = body
                return answer(body)
            return answer(self.folders[path.rsplit("/", 1)[1]]) if path.rsplit("/", 1)[1] in self.folders else missing()
        if path.startswith("/api/dashboards/uid/"):
            uid = path.rsplit("/", 1)[1]
            if uid not in self.dashboards:
                missing()
            return answer(self.dashboards[uid])
        if path == "/api/dashboards/db":
            board = {**body["dashboard"], "id": 7, "version": 3}
            self.dashboards[board["uid"]] = {"dashboard": board, "meta": {"folderUid": body["folderUid"]}}
            return answer({"status": "success"})
        if path.startswith("/api/v1/provisioning/contact-points"):
            if method == "GET":
                hidden = [{**c, "settings": {k: ("[REDACTED]" if k == "url" else v) for k, v in c["settings"].items()}}
                          for c in self.contacts.values()]
                return answer(hidden)
            self.contacts[body["uid"]] = body
            return answer(body)
        if path == "/api/v1/provisioning/policies":
            if method == "PUT":
                self.policy = body
            return answer(self.policy)
        if path.startswith("/api/v1/provisioning/alert-rules/"):
            assert method == "GET"
            uid = path.rsplit("/", 1)[1]
            for group in self.groups.values():
                for rule in group["rules"]:
                    if rule.get("uid") == uid:
                        return answer(rule)
            return missing()
        if path.startswith("/api/v1/provisioning/folder/"):
            name = path.rsplit("/", 1)[1]
            if method == "PUT":
                # Independent provider contract, pinned to Grafana v12.0.0
                # models.AlertRule.SetDashboardAndPanelFromAnnotations.
                for rule in body["rules"]:
                    annotations = rule.get("annotations", {})
                    dashboard = annotations.get("__dashboardUid__", "")
                    panel = annotations.get("__panelId__", "")
                    if bool(dashboard) != bool(panel):
                        message = "invalid alert rule: both annotations __dashboardUid__ and __panelId__ must be specified"
                        raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {},
                                                     io.BytesIO(json.dumps({"message": message}).encode()))
                    if dashboard:
                        assert isinstance(panel, str) and re.fullmatch(r"[+-]?[0-9]+", panel)
                        assert -(2**63) <= int(panel) < 2**63
                self.groups[name] = {**body, "rules": [{**r, "id": 1, "updated": "now"} for r in body["rules"]]}
                if self.normalize_rules:
                    # Observed from the isolated Grafana 12.0.0 API; do not use the provisioner's helper.
                    for rule in self.groups[name]["rules"]:
                        rule["keep_firing_for"] = "0s"
                        for query in rule["data"]:
                            query.setdefault("queryType", "")
                            query["model"].setdefault("intervalMs", 1000)
                            query["model"].setdefault("maxDataPoints", 43200)
                return answer(body)
            return answer(self.groups[name]) if name in self.groups else missing()
        raise AssertionError(f"unexpected Grafana call {method} {path}")


class FakeCloudflare:
    def __init__(self) -> None:
        self.hooks, self.policies, self.writes = [], [], []

    def call(self, method, path, body=None):
        if method != "GET":
            self.writes.append((method, path, body))
        if path.endswith("/load_balancers/pools"):
            return [{"id": "pool-b", "name": "tervory-server-b"}, {"id": "pool-a", "name": "tervory-server-a"},
                    {"id": "other", "name": "something-else"}]
        if path.endswith("/destinations/webhooks"):
            if method == "POST":
                self.hooks.append({**body, "id": "hook-1"})
                return {"id": "hook-1"}
            return self.hooks
        if path.endswith("/policies"):
            if method == "POST":
                self.policies.append({**body, "id": "pol-1"})
                return {"id": "pol-1"}
            return self.policies
        raise AssertionError(f"unexpected Cloudflare call {method} {path}")


ENV = {"GRAFANA_CLOUD_STACK_URL": "https://tervory.grafana.net", "GRAFANA_CLOUD_TOKEN": "grafana-token-value",
       "ALERT_EMAIL": "founder@example.com", "ALERT_ONCALL_URL": "https://oncall.example/integrations/v1/grafana_alerting/SECRETPATH/",
       "CLOUDFLARE_ACCOUNT_ID": "acct", "CLOUDFLARE_ALERT_WEBHOOK_URL": "https://oncall.example/integrations/v1/webhook/CFSECRET/"}
SECRETS = ("grafana-token-value", "SECRETPATH", "CFSECRET")


def run_once(grafana, cf, apply=True):
    run = provision.Run(apply=apply)
    provision.provision_grafana(provision.Grafana(ENV["GRAFANA_CLOUD_STACK_URL"], ENV["GRAFANA_CLOUD_TOKEN"], opener=grafana),
                                ENV, run)
    cloudflare_setup = provision._load_cloudflare()
    provision.provision_cloudflare(cf, cloudflare_setup, ENV, run)
    return run.changes


def test_provisioning_sends_everything_then_changes_nothing(capsys):
    grafana, cf = FakeGrafana(), FakeCloudflare()
    first = run_once(grafana, cf)
    assert "create folder Tervory servers" in first
    assert sum(c.startswith("upsert dashboard") for c in first) == 3
    assert set(grafana.dashboards) == {"tervory-overview", "tervory-logs", "tervory-costs"}
    assert {c["type"] for c in grafana.contacts.values()} == {"oncall", "email"}
    assert grafana.policy["receiver"] == "Tervory founder" and grafana.policy["group_by"] == ["alertname", "server"]
    rules = grafana.groups["tervory-servers"]["rules"]
    uids = {d["datasourceUid"] for r in rules for d in r["data"]}
    assert uids == {"prom-uid", "loki-uid", "__expr__"}, "this stack's own metrics and logs"
    policy = cf.policies[0]
    assert policy["alert_type"] == "load_balancing_health_alert"
    assert policy["filters"]["pool_id"] == ["pool-a", "pool-b"]
    assert policy["mechanisms"] == {"email": [{"id": "founder@example.com"}], "webhooks": [{"id": "hook-1"}]}
    grafana.writes.clear()
    cf.writes.clear()
    second = run_once(grafana, cf)
    assert all(c.startswith("write contact point") for c in second), second
    assert [w for w in grafana.writes if "contact-points" not in w[1]] == [], "a second run changes nothing else"
    assert cf.writes == []
    out = capsys.readouterr()
    for secret in SECRETS:
        assert secret not in out.out + out.err + "\n".join(first + second)


def test_plan_writes_nothing():
    grafana, cf = FakeGrafana(), FakeCloudflare()
    changes = run_once(grafana, cf, apply=False)
    assert changes and grafana.writes == [] and cf.writes == []


def test_settings_are_checked_before_anything_is_sent():
    with pytest.raises(SystemExit, match="GRAFANA_CLOUD_STACK_URL"):
        provision.Grafana("http://tervory.grafana.net", "t")
    with pytest.raises(SystemExit, match="ALERT_EMAIL"):
        provision.contact_integrations({**ENV, "ALERT_EMAIL": "not an address"})
    with pytest.raises(SystemExit, match="ALERT_ONCALL_URL"):
        provision.contact_integrations({**ENV, "ALERT_ONCALL_URL": ""})


def test_monitoring_files_use_no_secret_values():
    for path in MONITORING.rglob("*"):
        if path.is_file() and path.suffix in (".alloy", ".json", ".py", "") and "__pycache__" not in path.parts:
            text = path.read_text()
            assert not re.search(r"glc_[A-Za-z0-9+/=]{20,}|glsa_[A-Za-z0-9_]{20,}", text), path


def test_alerts_cover_the_servers_own_databases():
    rules = {r["uid"]: r for g in provision.load_alerts() for r in g["rules"]}
    for stanza, service in (("main", 'service="postgres"'), ("za", 'service="za-postgres"')):
        rule = rules[f"tervory-database-backup-missing-{stanza}"]
        expr = rule["data"][0]["model"]["expr"]
        assert service in expr and "database-backup" in expr and "[26h]" in expr
        assert rule["noDataState"] == "Alerting"
    assert "database-(takeover|fence)" in rules["tervory-database-takeover"]["data"][0]["model"]["expr"]
    assert "unwrap lag_bytes" in rules["tervory-database-standby-behind"]["data"][0]["model"]["expr"]


def test_grafana_only_skips_cloudflare_lb_pools(monkeypatch, capsys):
    grafana = FakeGrafana()
    real_grafana = provision.Grafana
    grafana_only_env = {k: v for k, v in ENV.items() if not k.startswith("CLOUDFLARE_")}
    monkeypatch.setattr(provision, "Grafana", lambda url, token: real_grafana(url, token, opener=grafana))
    monkeypatch.setattr(provision, "_load_cloudflare", lambda: (_ for _ in ()).throw(AssertionError("Cloudflare must not be loaded")))
    for k in list(provision.os.environ):
        if k.startswith(("GRAFANA_", "ALERT_", "CLOUDFLARE_")):
            monkeypatch.delenv(k, raising=False)
    for k, v in grafana_only_env.items():
        monkeypatch.setenv(k, v)

    assert provision.main(["plan", "--grafana-only"]) == 0
    assert grafana.writes == []
    assert "would change:" in capsys.readouterr().out

    assert provision.main(["apply", "--grafana-only"]) == 0
    assert set(grafana.dashboards) == {"tervory-overview", "tervory-logs", "tervory-costs"}
    assert "changed:" in capsys.readouterr().out


EMAIL_ENV = {key: ENV[key] for key in ("GRAFANA_CLOUD_STACK_URL", "GRAFANA_CLOUD_TOKEN", "ALERT_EMAIL")}


def run_email(grafana, *, apply=True, env=None):
    run = provision.Run(apply=apply)
    provision.provision_grafana_email(provision.Grafana(EMAIL_ENV["GRAFANA_CLOUD_STACK_URL"],
        EMAIL_ENV["GRAFANA_CLOUD_TOKEN"], opener=grafana), EMAIL_ENV if env is None else env, run)
    return run.changes


def unrelated_notifications(grafana):
    grafana.policy = {"receiver": "existing-default", "group_by": ["team"], "group_wait": "2m",
        "routes": [{"receiver": "existing-child", "object_matchers": [["team", "=", "operations"]],
                    "continue": True, "routes": [{"receiver": "nested", "matchers": ["severity=critical"]}]}]}
    grafana.contacts["existing-default"] = {"uid": "existing-default", "name": "existing-default",
        "type": "email", "settings": {"addresses": "unrelated@example.com"}, "disableResolveMessage": True}


def test_email_only_needs_no_oncall_and_preserves_root_routes_and_contacts(capsys):
    grafana = FakeGrafana()
    unrelated_notifications(grafana)
    unrelated_group = {"folderUid": "other-team", "title": "other-team", "interval": 120,
                       "rules": [{"uid": "unrelated-alert", "notification_settings": {"receiver": "other-team"}}]}
    grafana.groups["other-team"] = copy.deepcopy(unrelated_group)
    policy, contacts = copy.deepcopy(grafana.policy), copy.deepcopy(grafana.contacts)
    changes = run_email(grafana)
    assert changes
    assert grafana.policy == policy
    assert {k: grafana.contacts[k] for k in contacts} == contacts
    assert set(grafana.contacts) == {*contacts, provision.EMAIL_UID}
    assert grafana.groups["other-team"] == unrelated_group
    assert grafana.contacts[provision.EMAIL_UID]["type"] == "email"
    rules = grafana.groups["tervory-servers"]["rules"]
    assert {r["uid"] for r in rules} == {r["uid"] for g in provision.load_alerts() for r in g["rules"]}
    assert all(r["notification_settings"] == provision.EMAIL_NOTIFICATION for r in rules)
    assert not any("policies" in p for p in grafana.reads)
    assert not any("policies" in p or method == "DELETE" for method, p, _ in grafana.writes)
    assert not any(method == "PUT" and "contact-points" in p for method, p, _ in grafana.writes)
    grafana.writes.clear()
    assert run_email(grafana) == []
    assert grafana.writes == []
    assert EMAIL_ENV["ALERT_EMAIL"] not in "\n".join(changes) + capsys.readouterr().out


@pytest.mark.parametrize("existing", [False, True])
def test_email_plan_is_read_only_even_with_existing_notification_tree(existing):
    grafana = FakeGrafana()
    if existing:
        run_once(grafana, FakeCloudflare())
    unrelated_notifications(grafana)
    grafana.writes.clear()
    before = copy.deepcopy((grafana.policy, grafana.contacts, grafana.groups, grafana.folders, grafana.dashboards))
    assert run_email(grafana, apply=False)
    assert grafana.writes == []
    assert (grafana.policy, grafana.contacts, grafana.groups, grafana.folders, grafana.dashboards) == before


def test_email_adopts_only_exact_source_rules_preserving_legacy_contacts_and_policy():
    grafana = FakeGrafana()
    run_once(grafana, FakeCloudflare())
    unrelated_notifications(grafana)
    before = copy.deepcopy((grafana.policy, grafana.contacts))
    grafana.writes.clear()
    run_email(grafana)
    assert grafana.policy == before[0]
    assert {k: grafana.contacts[k] for k in before[1]} == before[1]
    assert [p for method, p, _ in grafana.writes if method == "PUT"] == [
        "/api/v1/provisioning/folder/tervory-servers/rule-groups/tervory-servers"]


@pytest.mark.parametrize("conflict", ["name", "uid", "address", "extra-integration"])
@pytest.mark.parametrize("apply", [False, True])
def test_email_contact_collision_fails_before_any_write(conflict, apply):
    grafana = FakeGrafana()
    run_email(grafana)
    cp = grafana.contacts[provision.EMAIL_UID]
    if conflict == "name":
        cp["name"] = "belongs-to-someone-else"
    elif conflict == "uid":
        cp["uid"] = "belongs-to-someone-else"
    elif conflict == "address":
        cp["settings"]["addresses"] = "other@example.com"
    else:
        grafana.contacts["extra"] = {**copy.deepcopy(cp), "uid": "extra", "type": "webhook"}
    grafana.writes.clear()
    with pytest.raises(provision.ConfigError, match="contact conflicts"):
        run_email(grafana, apply=apply)
    assert grafana.writes == []


@pytest.mark.parametrize("conflict", ["routing", "spec", "extra-rule", "interval", "folder", "foreign-uid", "extra-field"])
@pytest.mark.parametrize("apply", [False, True])
def test_email_unknown_rule_or_routing_ownership_fails_before_any_write(conflict, apply):
    grafana = FakeGrafana()
    run_once(grafana, FakeCloudflare())
    group = grafana.groups["tervory-servers"]
    rule = group["rules"][0]
    if conflict == "routing":
        rule["notification_settings"] = {"receiver": "other-team"}
    elif conflict == "spec":
        rule["labels"]["team"] = "other-team"
    elif conflict == "extra-rule":
        group["rules"].append({**copy.deepcopy(rule), "uid": "foreign-alert"})
    elif conflict == "interval":
        group["interval"] = 300
    elif conflict == "folder":
        rule["folderUID"] = "other-folder"
    elif conflict == "foreign-uid":
        grafana.groups["other-group"] = grafana.groups.pop("tervory-servers")
    else:
        rule["unknown_setting"] = "preserve-me"
    grafana.writes.clear()
    with pytest.raises(provision.ConfigError, match="cannot verify"):
        run_email(grafana, apply=apply)
    assert grafana.writes == []


@pytest.mark.parametrize("version", ["11.6.0", "unknown", ""])
def test_email_requires_known_per_rule_api_before_writes(version):
    grafana = FakeGrafana()
    grafana.version = version
    with pytest.raises(provision.ConfigError, match="Grafana 12"):
        run_email(grafana)
    assert grafana.writes == []


def test_email_validates_address_before_provider_calls():
    grafana = FakeGrafana()
    with pytest.raises(provision.ConfigError, match="ALERT_EMAIL"):
        run_email(grafana, env={**EMAIL_ENV, "ALERT_EMAIL": ""})
    assert grafana.writes == [] and grafana.reads == []


@pytest.mark.parametrize("command", ["plan", "apply"])
def test_email_cli_never_loads_cloudflare_or_irm(monkeypatch, capsys, command):
    grafana = FakeGrafana()
    unrelated_notifications(grafana)
    real = provision.Grafana
    monkeypatch.setattr(provision.os, "environ", dict(EMAIL_ENV))
    monkeypatch.setattr(provision, "Grafana", lambda url, token: real(url, token, opener=grafana))
    monkeypatch.setattr(provision, "_load_cloudflare", lambda: pytest.fail("Cloudflare must not load"))
    monkeypatch.setattr(provision, "contact_integrations", lambda env: pytest.fail("legacy IRM path must not run"))
    assert provision.main([command, "--grafana-only", "--email-only"]) == 0
    assert ("would change:" if command == "plan" else "changed:") in capsys.readouterr().out
    if command == "plan":
        assert grafana.writes == []


def test_email_cli_rejects_missing_no_lb_flag_before_provider(monkeypatch):
    monkeypatch.setattr(provision, "Grafana", lambda *a: pytest.fail("must reject before provider"))
    with pytest.raises(SystemExit) as exc:
        provision.main(["apply", "--email-only"])
    assert exc.value.code == 2


def test_email_workflow_is_explicit_opt_in_and_preserves_defaults():
    import yaml
    workflow = yaml.safe_load((ROOT / ".github/workflows/monitoring.yml").read_text())
    inputs = workflow[True]["workflow_dispatch"]["inputs"]
    assert inputs["email_only"]["default"] is False and inputs["grafana_only"]["default"] is False
    step = workflow["jobs"]["provision"]["steps"][-1]
    assert step["env"]["EMAIL_ONLY"] == "${{ inputs.email_only }}"
    assert '--grafana-only --email-only' in step["run"]


@pytest.mark.parametrize("email_only,grafana_only,flags", [
    ("false", "false", []), ("false", "true", ["--grafana-only"]),
    ("true", "true", ["--grafana-only", "--email-only"]), ("true", "false", None),
])
def test_workflow_shell_selects_only_requested_mode(tmp_path, email_only, grafana_only, flags):
    import yaml
    workflow = yaml.safe_load((ROOT / ".github/workflows/monitoring.yml").read_text())
    script = workflow["jobs"]["provision"]["steps"][-1]["run"]
    recorder = tmp_path / "python3"
    recorder.write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "$CALLS"\n')
    recorder.chmod(0o755)
    calls = tmp_path / "calls"
    result = subprocess.run(["/bin/bash", "-e", "-c", script], text=True, capture_output=True,
                            env={"PATH": str(tmp_path), "OP": "plan", "EMAIL_ONLY": email_only,
                                 "GRAFANA_ONLY": grafana_only, "CALLS": str(calls)}, check=False)
    if flags is None:
        assert result.returncode == 1 and not calls.exists()
    else:
        assert result.returncode == 0, result.stderr
        assert calls.read_text().splitlines() == ["ops/servers/monitoring/provision.py", "plan", *flags]



@pytest.mark.parametrize("annotations", [
    {"__dashboardUid__": "tervory-overview"}, {"__panelId__": "2"},
    {"__dashboardUid__": "tervory-overview", "__panelId__": "two"},
    {"__dashboardUid__": "tervory-overview", "__panelId__": str(2**63)},
])
def test_annotation_contract_fails_locally_before_any_provider_call(monkeypatch, annotations):
    groups = provision.load_alerts()
    groups[0]["rules"][0]["annotations"].update(annotations)
    monkeypatch.setattr(provision, "load_alerts", lambda: groups)
    grafana = FakeGrafana()
    with pytest.raises(provision.ConfigError, match="__panelId__"):
        run_email(grafana)
    assert grafana.reads == [] and grafana.writes == []


def test_rule_annotations_are_unlinked_and_complete_pairs_remain_valid():
    groups = provision.load_alerts()
    assert all(not any(k in r["annotations"] for k in ("__dashboardUid__", "__panelId__"))
               for g in groups for r in g["rules"])
    # A real panel exists; future explicit mappings remain supported.
    groups[0]["rules"][0]["annotations"].update({"__dashboardUid__": "tervory-overview", "__panelId__": "2"})
    provision.check(provision.load_dashboards(), groups)


def test_partial_apply_resume_preserves_objects_and_normalized_rules_are_idempotent():
    grafana = FakeGrafana(normalize_rules=True)
    unrelated_notifications(grafana)
    run_email(grafana)
    # State left by Grafana's atomic rule-group rejection after the five earlier creations.
    grafana.groups.clear()
    group = provision.with_datasources(provision.load_alerts(), "prom-uid", "loki-uid")[0]
    for rule in group["rules"]:
        rule["annotations"]["__dashboardUid__"] = "tervory-overview"
    client = provision.Grafana(EMAIL_ENV["GRAFANA_CLOUD_STACK_URL"], EMAIL_ENV["GRAFANA_CLOUD_TOKEN"], opener=grafana)
    path = "/api/v1/provisioning/folder/tervory-servers/rule-groups/tervory-servers"
    with pytest.raises(SystemExit, match="HTTP 400.*both annotations"):
        client.call("PUT", path, group)
    assert grafana.groups == {}
    before = copy.deepcopy((grafana.folders, grafana.dashboards, grafana.contacts, grafana.policy))
    grafana.writes.clear()
    assert len(run_email(grafana, apply=False)) == 1
    assert grafana.writes == []
    assert len(run_email(grafana)) == 1
    assert [(m, p) for m, p, _ in grafana.writes] == [("PUT", path)]
    assert (grafana.folders, grafana.dashboards, grafana.contacts, grafana.policy) == before
    grafana.writes.clear()
    assert run_email(grafana, apply=False) == []
    assert run_email(grafana) == []
    assert grafana.writes == []


@pytest.mark.parametrize("field,value", [
    ("intervalMs", 2000), ("maxDataPoints", 123), ("unknown", "custom"),
    ("queryType", "custom"), ("expression", "different"),
])
@pytest.mark.parametrize("apply", [False, True])
def test_query_normalization_still_rejects_custom_changes(field, value, apply):
    grafana = FakeGrafana(normalize_rules=True)
    run_email(grafana)
    query = grafana.groups["tervory-servers"]["rules"][0]["data"][1]
    if field == "queryType":
        query[field] = value
    else:
        query["model"][field] = value
    grafana.writes.clear()
    with pytest.raises(provision.ConfigError, match="cannot verify alert routing ownership"):
        run_email(grafana, apply=apply)
    assert grafana.writes == []
