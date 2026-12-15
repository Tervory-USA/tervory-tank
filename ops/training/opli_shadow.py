#!/usr/bin/env python3
"""Opli shadows the PayCo and Broadcast Studio builds (founder's plans, 14 Dec 2026).

For every ``opli.shadow_task`` the build-history collector wrote (a merged PayCo or Studio change:
the task, its parent commit, the files it touched and the accepted diff), Opli attempts the same
task from the parent commit with an open-weight model served on this machine (Tervor Lite base,
Qwen3-4B-Instruct-2507, litellm/local-model/install.py), and the attempt is checked:

* the product's own tests on the attempted tree (PayCo: the stdlib suite its CI runs; Studio: the
  files must compile, since its suite needs media tools this runner does not have),
* the same tests on the accepted tree, so a test that fails anyway proves nothing,
* how close the attempt's added lines are to the accepted diff's (the agent-written diff is the
  answer key: engine rule 3 lets it judge, never train).

Each attempt becomes one ``opli.shadow_attempt`` record. The attempt was written by an open-weight
model, so a passing attempt may train Tervor Code; a failing one is kept as a negative. Nothing
here calls a paid model or writes to a repository.

Usage:
  opli_shadow.py run --tasks DIR --out DIR --model-url http://127.0.0.1:18090 [--limit N]
Environment: GH_TOKEN (read-only clone of the private repositories).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import importlib.util

# The collector beside this file (its scrub and record shape), loaded by path: Tank has its own
# build_history module (the ingest), so a plain import could pick the wrong one.
_spec = importlib.util.spec_from_file_location("build_history_collector", Path(__file__).resolve().parent / "build_history.py")
build_history = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_history)

MODEL = "qwen3-4b-instruct-2507"
MAX_FILES = 4
MAX_FILE_BYTES = 10 * 1024
MAX_PROMPT_BYTES = 28 * 1024
TESTS = {
    "tervory-pay": ["python3", "-m", "unittest", "discover", "-s", "zinzan_pay", "-p", "test_*.py"],
}
FENCE = re.compile(r"^=== FILE: (?P<path>[^\n=]+?) ===\n```[^\n]*\n(?P<body>.*?)\n```", re.S | re.M)


def git(repo: Path, *args: str, timeout: int = 300) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                          timeout=timeout).stdout


def clone(name: str, token: str, root: Path) -> Path:
    target = root / name
    if target.exists():
        return target
    header = "AUTHORIZATION: basic " + base64.b64encode(f"x-access-token:{token}".encode()).decode()
    subprocess.run(["git", "-c", f"http.extraheader={header}", "clone", "--quiet", "--filter=blob:none",
                    f"https://github.com/Tervory-USA/{name}", str(target)], check=True, capture_output=True, timeout=900)
    return target


def prompt_for(task: dict, before: dict[str, str]) -> str:
    files = "\n\n".join(f"=== FILE: {path} ===\n```\n{text}\n```" for path, text in before.items())
    return (
        "You are Opli, Tervory's coding agent. Make the change described below.\n\n"
        f"Repository: {task['repository']}\nTask: {task.get('title', '')}\n\n{task.get('body', '')}\n\n"
        f"Current files (empty means the file does not exist yet):\n\n{files}\n\n"
        "Reply with the COMPLETE new content of every file you change, each exactly as\n"
        "=== FILE: <path> ===\n```\n<content>\n```\nand nothing else."
    )


def ask(model_url: str, prompt: str) -> tuple[str, float]:
    """One completion from the open-weight model on this runner's own loopback; nothing else."""
    import http.client
    from urllib.parse import urlsplit
    address = urlsplit(model_url)
    if address.scheme != "http" or address.hostname not in {"127.0.0.1", "::1"} or address.username:
        raise ValueError("Opli shadow accepts only the runner's loopback model server")
    body = json.dumps({"model": "tervor-lite", "temperature": 0.1, "max_tokens": 4096,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    started = time.monotonic()
    # No proxy, alternate scheme or redirect: only the validated loopback socket.
    client = http.client.HTTPConnection(address.hostname, address.port, timeout=1800)
    try:
        client.request("POST", "/v1/chat/completions", body=body, headers={"Content-Type": "application/json"})
        response = client.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Local inference returned HTTP {response.status}")
        reply = json.load(response)
    finally:
        client.close()
    return reply["choices"][0]["message"]["content"] or "", time.monotonic() - started


def parse(reply: str, allowed: set[str]) -> dict[str, str]:
    return {m["path"].strip(): m["body"] for m in FENCE.finditer(reply) if m["path"].strip() in allowed}


def added_lines(patch_or_files) -> set[str]:
    out = set()
    for item in patch_or_files:
        for line in (item.get("patch") or "").splitlines():
            if line.startswith("+") and not line.startswith("+++") and line[1:].strip():
                out.add(line[1:].strip())
    return out


def attempt_lines(before: dict[str, str], after: dict[str, str]) -> set[str]:
    out = set()
    for path, text in after.items():
        old = {line.strip() for line in before.get(path, "").splitlines()}
        out |= {line.strip() for line in text.splitlines() if line.strip() and line.strip() not in old}
    return out


def similarity(a: set[str], b: set[str]) -> float:
    return round(len(a & b) / len(a | b), 3) if a or b else 0.0


def tree_passes(repo: Path, rev: str, name: str, overlay: dict[str, str] | None = None) -> bool | None:
    """The product's own check on one tree; None when this runner cannot judge it."""
    with tempfile.TemporaryDirectory(prefix="opli-shadow-") as directory:
        root = Path(directory)
        subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", "--force", str(root / "t"), rev],
                       check=True, capture_output=True, timeout=600)
        tree = root / "t"
        try:
            for path, text in (overlay or {}).items():
                target = tree / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": directory, "PYTHONDONTWRITEBYTECODE": "1"}
            command = TESTS.get(name)
            if command is None:
                changed = [p for p in (overlay or {}) if p.endswith(".py")]
                if not changed:
                    return None
                command = ["python3", "-m", "py_compile", *changed]
            try:
                result = subprocess.run(command, cwd=tree, env=env, capture_output=True, timeout=900)
            except subprocess.TimeoutExpired:
                return False
            return result.returncode == 0
        finally:
            subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(tree)], capture_output=True)


def run_task(task: dict, repo: Path, model_url: str, *, asker=ask) -> dict | None:
    data = task["input"]
    name, parent = data["repository"], data.get("parent")
    paths = data.get("files") or []
    if not parent or not paths or len(paths) > MAX_FILES:
        build_history.COUNTS.add("shadow_skipped_size")
        return None
    before = {}
    for path in paths:
        try:
            text = git(repo, "show", f"{parent}:{path}")
        except subprocess.CalledProcessError:
            text = ""
        if len(text.encode()) > MAX_FILE_BYTES:
            build_history.COUNTS.add("shadow_skipped_size")
            return None
        before[path] = text
    prompt = prompt_for(data, before)
    if len(prompt.encode()) > MAX_PROMPT_BYTES:
        build_history.COUNTS.add("shadow_skipped_size")
        return None
    reply, seconds = asker(model_url, prompt)
    after = parse(reply, set(paths))
    merge = task["source_ref"].rsplit(":", 1)[-1]
    reference_pass = tree_passes(repo, merge, name) if merge != "merged" else None
    attempt_pass = tree_passes(repo, parent, name, after) if after else False
    score = similarity(attempt_lines(before, after), added_lines(task["output"].get("files") or []))
    passed = bool(after) and attempt_pass is True and reference_pass is not False and score >= 0.25
    pr = {"number": task["pr"], "html_url": task.get("url"), "user": {"login": "opli"}, "created_at": task.get("created_at"),
          "closed_at": task.get("closed_at"), "merged_at": task.get("merged_at"), "head": {"ref": ""}}
    record = build_history.base_record(
        f"Tervory-USA/{name}", pr, "opli.shadow_attempt", f"{merge}:{MODEL}",
        polarity="positive" if passed else "negative",
        input={**data, "files_before": {p: build_history.scrub(t, MAX_FILE_BYTES) for p, t in before.items()}},
        output={"files": {p: build_history.scrub(t, MAX_FILE_BYTES * 2) for p, t in after.items()},
                "model": MODEL, "seconds": round(seconds, 1), "attempt_tests_pass": attempt_pass,
                "reference_tests_pass": reference_pass, "similarity_to_accepted": score,
                "parsed_files": len(after), "shadow_product": task.get("shadow_product")},
        approved_by="checks" if passed else "checks failed", provider=MODEL)
    record["holdout"] = build_history.holdout(record)
    build_history.COUNTS.add("shadow_pass" if passed else "shadow_fail")
    return record


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="op", required=True)
    r = sub.add_parser("run")
    r.add_argument("--tasks", type=Path, required=True)
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--model-url", required=True)
    r.add_argument("--limit", type=int, default=20)
    args = parser.parse_args(argv)
    token = os.environ.get("GH_TOKEN", "")
    tasks = [json.loads(line) for part in sorted(args.tasks.glob("part-*.jsonl"))
             for line in part.read_text().splitlines() if '"opli.shadow_task"' in line]
    tasks = [t for t in tasks if t.get("task_type") == "opli.shadow_task"]
    tasks.sort(key=lambda t: sum(len(f.get("patch") or "") for f in t["output"].get("files") or []))
    args.out.mkdir(parents=True, exist_ok=True)
    writer = build_history.PartWriter(args.out)
    summary = {"tasks": len(tasks), "attempted": 0, "passed": 0, "by_product": {}}
    root = Path(tempfile.mkdtemp(prefix="opli-shadow-repos-"))
    try:
        for task in tasks:
            if summary["attempted"] >= args.limit:
                break
            repo = clone(task["input"]["repository"], token, root)
            record = run_task(task, repo, args.model_url)
            if record is None:
                continue
            writer.write(record)
            summary["attempted"] += 1
            summary["passed"] += record["polarity"] == "positive"
            product = record["output"]["shadow_product"]
            row = summary["by_product"].setdefault(product, {"attempted": 0, "passed": 0})
            row["attempted"] += 1
            row["passed"] += record["polarity"] == "positive"
            print(f"{task['source_ref']}: {record['polarity']} (similarity {record['output']['similarity_to_accepted']}, "
                  f"{record['output']['seconds']} s)", flush=True)
    finally:
        writer.close()
        shutil.rmtree(root, ignore_errors=True)
    summary.update(parts=writer.names, records=summary["attempted"], counts=dict(build_history.COUNTS),
                   by_task={"opli.shadow_attempt": summary["attempted"]})
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True))
    print(json.dumps({k: summary[k] for k in ("tasks", "attempted", "passed", "by_product")}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
