#!/usr/bin/env python3
"""tervory-metrics: the server's own numbers, written for Grafana Alloy to ship (founder, 25 Nov 2026).

Runs on each server as a systemd service (installed by bootstrap.sh), as root, standard library
only. Every 15 seconds it writes one Prometheus text file, atomically, to
/var/lib/tervory-metrics/tervory.prom. Alloy (the `alloy` service in the production compose)
reads that folder read-only and sends it to Grafana Cloud with this server's name.

Why a host-side writer and not Alloy reading the host directly: the production compose mounts
no Docker socket, no /proc, no /sys and no /var/lib/docker into any container (founder's rule;
the Docker socket is root on the host, and a container that reads the host's /proc or the
containers' config files can read every other container's secrets). This writer already runs
as root next to the updater; Alloy only ever sees the numbers below.

What it writes (every series carries the service name, never a value from a container's
environment):
  tervory_container_*       per compose service: running, healthy (Docker health check),
                            restarts, OOM kills, CPU seconds, memory in use, memory and CPU caps,
                            network bytes; plus an info series with the image tag (the commit)
  tervory_host_*            CPU seconds by mode, CPU count, load, memory and swap, disk space of
                            / and Docker's data root, network bytes per physical interface
  tervory_release_*         the release this server runs (commit), when it was applied, its
                            status, how many releases were refused, and when the last rollback
                            happened (from the updater's state file)
  tervory_exporter_*        when this file was last written (so a stopped writer is noticed)

  host_metrics.py once  --out DIR     write the file once
  host_metrics.py loop  --out DIR     write it every --interval seconds (the systemd service)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

PROJECT = "tervory"
FILE_NAME = "tervory.prom"
STATE = Path("/var/lib/tervory/state.json")
RELEASES = Path("/var/lib/tervory/releases")
CPU_MODES = ("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal")
# Interfaces that are not the server's own link: loopback, Docker's bridges and container ends.
VIRTUAL_NIC = re.compile(r"lo|docker\d*|br-[0-9a-f]+|veth[0-9a-f]+")
SHA = re.compile(r"[0-9a-f]{40}")


def escape(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


class Writer:
    """Prometheus text format: HELP and TYPE once per metric, then its samples."""

    def __init__(self) -> None:
        self.meta: dict[str, tuple[str, str]] = {}
        self.samples: dict[str, list[str]] = {}

    def add(self, name: str, kind: str, help_text: str, value: float, **labels: str) -> None:
        self.meta.setdefault(name, (kind, help_text))
        rendered = ",".join(f'{k}="{escape(v)}"' for k, v in sorted(labels.items()))
        number = repr(float(value)) if not float(value).is_integer() else str(int(value))
        self.samples.setdefault(name, []).append(f"{name}{{{rendered}}} {number}" if rendered else f"{name} {number}")

    def text(self) -> str:
        out = []
        for name in sorted(self.samples):
            kind, help_text = self.meta[name]
            out += [f"# HELP {name} {help_text}", f"# TYPE {name} {kind}", *self.samples[name]]
        return "\n".join(out) + "\n"


@dataclass
class Host:
    """Where the numbers come from; tests point every path at a fake tree."""
    proc: Path = Path("/proc")
    cgroup_root: Path = Path("/sys/fs/cgroup")
    state: Path = STATE
    releases: Path = RELEASES
    disks: tuple[str, ...] = ("/", "/var/lib/docker")
    docker: Callable[[list[str]], str] | None = None
    statvfs: Callable[[str], os.statvfs_result] = os.statvfs
    clock: Callable[[], float] = time.time
    clock_ticks: int = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100

    def run_docker(self, args: list[str]) -> str:
        if self.docker is not None:
            return self.docker(args)
        return subprocess.run(["docker", *args], capture_output=True, text=True, check=True, timeout=20).stdout


def read(path: Path) -> str:
    try:
        return path.read_text()
    except OSError:
        return ""


def net_dev(text: str) -> dict[str, tuple[int, int]]:
    """/proc/net/dev -> {interface: (received bytes, sent bytes)}."""
    out = {}
    for line in text.splitlines()[2:]:
        if ":" not in line:
            continue
        name, fields = line.split(":", 1)
        values = fields.split()
        if len(values) >= 9:
            out[name.strip()] = (int(values[0]), int(values[8]))
    return out


# ---------------------------------------------------------------- host

def host_metrics(host: Host, w: Writer) -> None:
    stat = read(host.proc / "stat").splitlines()
    cpus = 0
    for line in stat:
        parts = line.split()
        if parts and parts[0] == "cpu":
            for mode, ticks in zip(CPU_MODES, parts[1:]):
                w.add("tervory_host_cpu_seconds_total", "counter", "CPU time of the whole server by mode.",
                      int(ticks) / host.clock_ticks, mode=mode)
        elif parts and re.fullmatch(r"cpu\d+", parts[0]):
            cpus += 1
    if cpus:
        w.add("tervory_host_cpus", "gauge", "CPU threads of the server.", cpus)
    load = read(host.proc / "loadavg").split()
    for window, value in zip(("1m", "5m", "15m"), load[:3]):
        w.add("tervory_host_load", "gauge", "Load average.", float(value), window=window)
    meminfo = {}
    for line in read(host.proc / "meminfo").splitlines():
        match = re.fullmatch(r"(\w+):\s+(\d+)(?: kB)?", line.strip())
        if match:
            meminfo[match[1]] = int(match[2]) * 1024
    for key, name, text in (("MemTotal", "tervory_host_memory_total_bytes", "Memory of the server."),
                            ("MemAvailable", "tervory_host_memory_available_bytes", "Memory still available."),
                            ("SwapTotal", "tervory_host_swap_total_bytes", "Swap size."),
                            ("SwapFree", "tervory_host_swap_free_bytes", "Swap not in use.")):
        if key in meminfo:
            w.add(name, "gauge", text, meminfo[key])
    seen_devices = set()
    for mount in host.disks:
        try:
            st = host.statvfs(mount)
        except OSError:
            continue
        device = (st.f_fsid, st.f_blocks)
        if device in seen_devices:
            continue  # same filesystem as one already written
        seen_devices.add(device)
        w.add("tervory_host_disk_size_bytes", "gauge", "Size of the filesystem.", st.f_blocks * st.f_frsize, mount=mount)
        w.add("tervory_host_disk_available_bytes", "gauge", "Space left for normal use.", st.f_bavail * st.f_frsize,
              mount=mount)
    for device, (rx, tx) in sorted(net_dev(read(host.proc / "net/dev")).items()):
        if VIRTUAL_NIC.fullmatch(device):
            continue
        w.add("tervory_host_network_receive_bytes_total", "counter", "Bytes received.", rx, device=device)
        w.add("tervory_host_network_transmit_bytes_total", "counter", "Bytes sent.", tx, device=device)
    for line in stat:
        if line.startswith("btime "):
            w.add("tervory_host_boot_time_seconds", "gauge", "When the server last booted.", int(line.split()[1]))


# ---------------------------------------------------------------- containers

def cgroup_dir(host: Host, pid: int) -> Path | None:
    """The container's cgroup v2 folder, from its first process (works for either cgroup driver)."""
    for line in read(host.proc / str(pid) / "cgroup").splitlines():
        if line.startswith("0::"):
            return host.cgroup_root / line[3:].lstrip("/")
    return None


def cpu_cap(text: str) -> float:
    """cpu.max "200000 100000" -> 2.0 CPUs; "max ..." -> 0 (no cap)."""
    parts = text.split()
    if len(parts) == 2 and parts[0] != "max":
        return int(parts[0]) / int(parts[1])
    return 0.0


def container_metrics(host: Host, w: Writer) -> int:
    ids = host.run_docker(["ps", "--all", "--quiet", "--no-trunc", "--filter", f"label=com.docker.compose.project={PROJECT}"]).split()
    if not ids:
        return 0
    containers = json.loads(host.run_docker(["inspect", *ids]) or "[]")
    for c in containers:
        labels = (c.get("Config") or {}).get("Labels") or {}
        service = labels.get("com.docker.compose.service", "")
        if not service:
            continue
        state = c.get("State") or {}
        oneshot = labels.get("tervory.oneshot") == "true"
        running = state.get("Status") == "running"
        tag = str((c.get("Config") or {}).get("Image", "")).split("@", 1)[0].rsplit(":", 1)
        image_tag = tag[1] if len(tag) == 2 and "/" not in tag[1] else ""
        base = {"service": service}
        w.add("tervory_container_info", "gauge", "One per container; image_tag is the commit or version it runs.", 1,
              **base, image_tag=image_tag[:40], oneshot=str(oneshot).lower(),
              status=str(state.get("Status", "")))
        w.add("tervory_container_running", "gauge", "1 while the container runs.", int(running), **base)
        if not oneshot:
            health = (state.get("Health") or {}).get("Status")
            healthy = running and health in (None, "healthy")
            w.add("tervory_container_healthy", "gauge",
                  "1 while running and its health check passes (0 when starting, unhealthy, restarting or stopped).",
                  int(healthy), **base)
        w.add("tervory_container_restarts", "gauge", "Restarts Docker made since the container was created.",
              int(c.get("RestartCount") or 0), **base)
        w.add("tervory_container_oom_killed", "gauge", "1 if the last exit was the kernel's out-of-memory kill.",
              int(bool(state.get("OOMKilled"))), **base)
        memory_cap = int((c.get("HostConfig") or {}).get("Memory") or 0)
        nano_cpus = int((c.get("HostConfig") or {}).get("NanoCpus") or 0)
        pid = int(state.get("Pid") or 0)
        folder = cgroup_dir(host, pid) if running and pid else None
        if folder is not None:
            current = read(folder / "memory.current").strip()
            if current.isdigit():
                w.add("tervory_container_memory_bytes", "gauge", "Memory the container uses now (cgroup).",
                      int(current), **base)
            limit = read(folder / "memory.max").strip()
            if limit.isdigit():
                memory_cap = int(limit)
            for line in read(folder / "cpu.stat").splitlines():
                if line.startswith("usage_usec "):
                    w.add("tervory_container_cpu_seconds_total", "counter", "CPU time the container used.",
                          int(line.split()[1]) / 1e6, **base)
            cap = cpu_cap(read(folder / "cpu.max"))
            if cap:
                nano_cpus = int(cap * 1e9)
            for line in read(folder / "memory.events").splitlines():
                if line.startswith("oom_kill "):
                    w.add("tervory_container_oom_kills_total", "counter", "Processes the kernel killed for memory.",
                          int(line.split()[1]), **base)
            rx = tx = 0
            for device, (r, t) in net_dev(read(host.proc / str(pid) / "net/dev")).items():
                if device != "lo":
                    rx, tx = rx + r, tx + t
            w.add("tervory_container_network_receive_bytes_total", "counter", "Bytes the container received.", rx, **base)
            w.add("tervory_container_network_transmit_bytes_total", "counter", "Bytes the container sent.", tx, **base)
        if memory_cap:
            w.add("tervory_container_memory_limit_bytes", "gauge", "The container's memory cap.", memory_cap, **base)
        if nano_cpus:
            w.add("tervory_container_cpu_limit", "gauge", "The container's CPU cap, in CPUs.", nano_cpus / 1e9, **base)
    return len(containers)


# ---------------------------------------------------------------- release (updater state)

def release_metrics(host: Host, w: Writer) -> None:
    try:
        state = json.loads(host.state.read_text())
    except (OSError, ValueError):
        return
    sha = ""
    current = str(state.get("current") or "")
    if re.fullmatch(r"[0-9a-f]{64}", current):
        try:
            sha = str(json.loads((host.releases / current / "release.json").read_text()).get("sha", ""))
        except (OSError, ValueError):
            sha = ""
    if SHA.fullmatch(sha):
        w.add("tervory_release_info", "gauge", "The release this server runs (commit).", 1, sha=sha)
    status = str(state.get("status") or "new")
    if status not in {"new", "applied", "failed", "refused"}:
        status = "unknown"
    w.add("tervory_release_status", "gauge", "1 for the updater's last result.", 1, status=status)
    w.add("tervory_release_updated_timestamp_seconds", "gauge", "When the updater last changed its state.",
          float(state.get("at") or 0))
    w.add("tervory_release_failed_total", "gauge", "Releases this server refused or rolled back (kept: last 20).",
          len(state.get("failed") or []))
    w.add("tervory_release_rollbacks_total", "counter", "Rollbacks on this server (automatic and by hand).",
          int(state.get("rollbacks") or 0))
    w.add("tervory_release_rollback_timestamp_seconds", "gauge", "When the last rollback happened (0: never).",
          float(state.get("rolled_back_at") or 0))


# ---------------------------------------------------------------- write

def collect(host: Host) -> str:
    w = Writer()
    host_metrics(host, w)
    try:
        container_metrics(host, w)
        docker_ok = 1
    except (subprocess.SubprocessError, OSError, ValueError):
        docker_ok = 0
    w.add("tervory_exporter_docker_up", "gauge", "1 when Docker answered this round.", docker_ok)
    release_metrics(host, w)
    w.add("tervory_exporter_last_run_timestamp_seconds", "gauge", "When this file was written.", host.clock())
    return w.text()


def write_atomically(folder: Path, text: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / FILE_NAME
    tmp = folder / f".{FILE_NAME}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    with os.fdopen(fd, "w") as stream:
        stream.write(text)
    tmp.replace(target)  # Alloy never reads half a file
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=["once", "loop"])
    parser.add_argument("--out", default="/var/lib/tervory-metrics")
    parser.add_argument("--interval", type=float, default=15.0)
    args = parser.parse_args(argv)
    host = Host()
    while True:
        started = time.monotonic()
        write_atomically(Path(args.out), collect(host))
        if args.command == "once":
            return 0
        time.sleep(max(1.0, args.interval - (time.monotonic() - started)))


if __name__ == "__main__":
    sys.exit(main())
