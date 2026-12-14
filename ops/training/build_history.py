#!/usr/bin/env python3
"""Tervory's own build as training data (founder, 14 Dec 2026: "the data to train is right here").

Reads the GitHub history of Tervory's own repositories and writes training records for
Tervor Code (Opli) and Tank. Every record is Tervory-owned work: our pull requests, their
diffs, the reviews, the CI failures and the commits that fixed them, reverted changes and
the founder's own corrections. Nothing here calls a model.

Record kinds (``task_type`` always starts with ``opli.``, the Tervor Code product):

* ``opli.pr_change``    the task (title + body) -> the merged diff                (positive)
* ``opli.pr_rejected``  the task -> a diff that was closed without merging         (negative)
* ``opli.pr_reverted``  the task -> a merged diff that a later PR reverted         (negative)
* ``opli.ci_fix``       a failing check's report + the files it touched -> the next
                        commit's diff that made the checks pass                    (positive)
* ``opli.review_fix``   a review comment on a hunk -> the next commit's change to that file
* ``opli.founder_correction``  the PR context -> the founder's own words on it     (positive)
* ``opli.pr_comment``   an agent's report posted under the founder's login (judging only)

Each record names who wrote its output (``provider``): engine rule 3 lets Anthropic, OpenAI,
Google, xAI and Moonshot outputs judge Tervor but never train it, so agent-written diffs (claude/,
codex/, anti/, grok/ branches) are judging references and eval tasks; the founder's own words
(``human``) and our tools' output (``tervory``) train.

PayCo (tervory-pay) and Broadcast Studio (tervory-opli ``studio/``) changes are also written
as ``shadow`` tasks: Opli shadows the build of those products (founder's plans) by attempting
each task from its parent commit and being scored against the accepted diff.

Secrets: every text field passes the credential patterns of Tank's code history
(tank/code_sessions.py), private key blocks are cut, and the workflow runs gitleaks over the
written files; a value gitleaks finds is replaced with ``[redacted]`` by ``redact``. Counts
of what was redacted are kept, never the values.

Usage:
  build_history.py collect --org Tervory-USA --out DIR [--repos a,b] [--days N | --all]
  build_history.py redact --dir DIR --report gitleaks.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

API = "https://api.github.com"
PLATFORM = "00000000-0000-0000-0000-000000000001"
LICENCE = "Tervory-owned source"
FOUNDER_LOGINS = frozenset({"zenascapetown-code"})
SHADOW_PRODUCTS = {"tervory-pay": ("", "payco"), "tervory-opli": ("studio/", "broadcast-studio")}

MAX_PATCH_FILE = 24 * 1024
MAX_PATCH_TOTAL = 160 * 1024
MAX_TEXT = 12 * 1024
MAX_COMMITS = 40
MAX_CI_COMMITS = 15
PART_BYTES = 8 * 1024 * 1024

# The credential families of Tank's code history (tank/code_sessions.py), plus provider keys
# seen in this build (HF, Cloudflare, Stripe restricted, Mux, Zitadel PAT, age keys).
_PATTERNS = [
    r'\bAKIA[0-9A-Z]{16}\b', r'\bghp_[A-Za-z0-9]{20,}\b', r'\bgho_[A-Za-z0-9]{20,}\b',
    r'\bghs_[A-Za-z0-9]{20,}\b', r'\bgithub_pat_[A-Za-z0-9_]{20,}\b',
    r'\bxox[baprs]-[A-Za-z0-9-]{10,}', r'\bsk-ant-[A-Za-z0-9_\-]{10,}',
    r'(?<![A-Za-z0-9_])sk-[A-Za-z0-9_\-]{20,}', r'\b(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{8,}',
    r'\bAIza[0-9A-Za-z_\-]{30,}', r'\beyJ[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}',
    r'\bhf_[A-Za-z0-9]{30,}\b', r'\bAGE-SECRET-KEY-1[0-9A-Z]{50,}\b',
    r'''(?:^|[^A-Za-z0-9])(?:aws_secret_access_key|api[_-]?key|secret[_-]?key|client[_-]?secret|password|passwd|access[_-]?token|auth[_-]?token|private[_-]?key|signing[_-]?key)['"]?\s*[:=]\s*['"]?[^\s'"#$]{12,}''',
    r'tv[rd]?1\.(?:us-east|za)\.[A-Za-z0-9_.-]+', r'tzd1\.[A-Za-z0-9_.-]+', r'\brk_pub_[A-Za-z0-9_]{16,}',
    r'postgres(?:ql)?://[^\s:@/]+:[^\s@/]{6,}@',
]
SECRET = re.compile("|".join(_PATTERNS), re.I)
PRIVATE_KEY = re.compile(r"-----BEGIN ((?:RSA |OPENSSH |EC |DSA |PGP |ENCRYPTED )?PRIVATE KEY)-----[\s\S]*?(?:-----END \1-----|$)")


# Engine rule 3 (tank/training_jobs/tervor_providers.py): outputs written by Anthropic, OpenAI,
# Google, xAI or Moonshot models may judge Tervor but never train it. Most of this build was
# written by agents (claude/, codex/, anti/, grok/ branches), so every record names who wrote its
# output. Those rows score Opli's shadow attempts and serve as eval tasks; the founder's own words
# and code ("human") and our deterministic tools ("tervory") train.
BRANCH_PROVIDERS = {"claude": "anthropic", "codex": "openai", "anti": "google", "antigravity": "google",
                    "gemini": "google", "grok": "xai", "kimi": "moonshot", "lock": "tervory",
                    "automation": "tervory", "dependabot": "tervory"}
AGENT_MARKS = re.compile(r"Generated (?:by|with) \[?Claude|Claude Code|Co-Authored-By: Claude|claude\.ai/code|"
                         r"Codex|chatgpt\.com|Antigravity|Gemini|Grok|Cursor Agent|🤖", re.I)


def branch_provider(branch: str | None) -> str:
    head = (branch or "").split("/", 1)[0].lower()
    return BRANCH_PROVIDERS.get(head, "unknown")


def text_provider(text: str | None, fallback: str) -> str:
    """Who wrote a comment or commit message: an agent's footer names it, else the fallback."""
    body = text or ""
    if re.search(r"Claude|anthropic", body, re.I) and AGENT_MARKS.search(body):
        return "anthropic"
    if re.search(r"Codex|chatgpt", body, re.I):
        return "openai"
    if re.search(r"Antigravity|Gemini", body, re.I):
        return "google"
    if re.search(r"\bGrok\b", body, re.I):
        return "xai"
    return fallback


class Counts(dict):
    def add(self, key: str, n: int = 1) -> None:
        self[key] = self.get(key, 0) + n


COUNTS = Counts()


def scrub(text: str | None, limit: int = MAX_TEXT) -> str:
    """Cut private key blocks and whole lines that carry a credential; cap the length."""
    if not text:
        return ""
    if PRIVATE_KEY.search(text):
        COUNTS.add("redacted_private_keys")
        text = PRIVATE_KEY.sub("[redacted]", text)
    lines = []
    for line in text.split("\n"):
        if SECRET.search(line):
            COUNTS.add("redacted_lines")
            lines.append("[redacted]")
        else:
            lines.append(line)
    text = "\n".join(lines)
    if len(text.encode()) > limit:
        text = text.encode()[:limit].decode(errors="ignore") + "\n[cut]"
    return text


def stable_id(*parts: object) -> str:
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).hexdigest()[:32]


# ---------------------------------------------------------------- GitHub (REST only)

class GitHub:
    def __init__(self, token: str, *, opener=None, sleep=time.sleep):
        self.token = token
        self.open = opener or urllib.request.urlopen
        self.sleep = sleep
        self.calls = 0

    def get(self, path: str, params: dict | None = None):
        url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
        for attempt in range(6):
            request = urllib.request.Request(url, headers={
                "Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "tervory-build-history"})
            try:
                with self.open(request, timeout=60) as response:
                    self.calls += 1
                    remaining = int(response.headers.get("X-RateLimit-Remaining", "1000"))
                    if remaining < 50:
                        reset = int(response.headers.get("X-RateLimit-Reset", "0"))
                        self.sleep(max(5, reset - int(time.time()) + 5))
                    return json.loads(response.read() or b"null")
            except urllib.error.HTTPError as error:
                if error.code in (403, 429) and error.headers.get("X-RateLimit-Remaining") == "0":
                    reset = int(error.headers.get("X-RateLimit-Reset", "0"))
                    self.sleep(max(5, reset - int(time.time()) + 5))
                    continue
                if error.code in (502, 503, 504):
                    self.sleep(2 ** attempt)
                    continue
                if error.code in (404, 409, 410, 422):
                    return None
                raise
            except (urllib.error.URLError, TimeoutError):
                self.sleep(2 ** attempt)
        raise RuntimeError(f"GitHub kept failing for {path}")

    def pages(self, path: str, params: dict | None = None, limit: int = 100000):
        """Page with per_page=100&page=N (never --paginate's silent stop)."""
        out = []
        for page in range(1, 1000):
            batch = self.get(path, {**(params or {}), "per_page": 100, "page": page})
            if not batch:
                break
            out.extend(batch)
            if len(batch) < 100 or len(out) >= limit:
                break
        return out[:limit]


# ---------------------------------------------------------------- one pull request

def patch_of(files: list[dict], prefix: str = "") -> tuple[list[dict], int]:
    """Changed files with their unified-diff hunks, scrubbed and capped."""
    out, total, cut = [], 0, 0
    for item in files or []:
        name = item.get("filename") or ""
        if prefix and not name.startswith(prefix):
            continue
        patch = scrub(item.get("patch") or "", MAX_PATCH_FILE)
        if total + len(patch.encode()) > MAX_PATCH_TOTAL:
            cut += 1
            patch = ""
        total += len(patch.encode())
        out.append({"path": name, "status": item.get("status"), "additions": item.get("additions", 0),
                    "deletions": item.get("deletions", 0), "patch": patch})
    if cut:
        COUNTS.add("patches_over_cap", cut)
    return out, cut


def failing_checks(gh: GitHub, repo: str, sha: str) -> list[dict]:
    data = gh.get(f"/repos/{repo}/commits/{sha}/check-runs", {"per_page": 100}) or {}
    bad = []
    for run in data.get("check_runs") or []:
        if run.get("conclusion") in ("failure", "timed_out"):
            output = run.get("output") or {}
            bad.append({"name": run.get("name"), "conclusion": run.get("conclusion"),
                        "title": scrub(output.get("title"), 500),
                        "summary": scrub(output.get("summary"), 3000),
                        "text": scrub(output.get("text"), 3000)})
    return bad


def base_record(repo: str, pr: dict, kind_task: str, ref: str, *, polarity: str, input: dict, output: dict,
                approved_by: str, product: str = "opli", provider: str | None = None) -> dict:
    name = repo.split("/", 1)[1]
    provider = provider or branch_provider((pr.get("head") or {}).get("ref"))
    COUNTS.add(f"provider_{provider}")
    return {
        "id": stable_id(repo, pr["number"], kind_task, ref),
        "tenant_id": PLATFORM, "agent": "opli", "product": product, "kind": "own",
        "task_type": kind_task, "provider": provider, "licence": LICENCE,
        "source": f"github:{repo}", "source_ref": f"{name}#{pr['number']}:{ref}",
        "repository": name, "pr": pr["number"], "url": pr.get("html_url"),
        "author": (pr.get("user") or {}).get("login"), "approved_by": approved_by,
        "created_at": pr.get("created_at"), "closed_at": pr.get("closed_at"), "merged_at": pr.get("merged_at"),
        "polarity": polarity, "public": False, "client_matter": False, "holdout": False,
        "input": input, "output": output,
    }


def holdout(record: dict) -> bool:
    """One in ten tasks is held back for judging, by a hash of the task that never moves."""
    return int(stable_id(record["repository"], record["pr"]), 16) % 10 == 0


def pr_records(gh: GitHub, repo: str, pr: dict, reverted: set[int]) -> list[dict]:
    name = repo.split("/", 1)[1]
    number = pr["number"]
    detail = gh.get(f"/repos/{repo}/pulls/{number}") or pr
    merged = bool(detail.get("merged_at"))
    merged_by = (detail.get("merged_by") or {}).get("login") or ""
    files = gh.pages(f"/repos/{repo}/pulls/{number}/files", limit=3000)
    changed, _ = patch_of(files)
    task = {"repository": name, "title": scrub(detail.get("title"), 500), "body": scrub(detail.get("body")),
            "base": (detail.get("base") or {}).get("ref"), "head_branch": (detail.get("head") or {}).get("ref"),
            "parent": (detail.get("base") or {}).get("sha"), "files": [f["path"] for f in changed]}
    records = []
    if merged:
        kind = "opli.pr_reverted" if number in reverted else "opli.pr_change"
        records.append(base_record(repo, detail, kind, detail.get("merge_commit_sha") or "merged",
                                   polarity="negative" if number in reverted else "positive",
                                   input=task, output={"files": changed},
                                   approved_by=f"merged by {merged_by}" if merged_by else "merged"))
    else:
        records.append(base_record(repo, detail, "opli.pr_rejected", "closed", polarity="negative",
                                   input=task, output={"files": changed}, approved_by="closed without merge"))
    # Shadow tasks: PayCo and Broadcast Studio (Opli learns these products' builds).
    shadow = SHADOW_PRODUCTS.get(name)
    if merged and shadow is not None:
        prefix, product = shadow
        scoped, _ = patch_of(files, prefix)
        if scoped:
            records.append(base_record(repo, detail, "opli.shadow_task", detail.get("merge_commit_sha") or "merged",
                                       polarity="positive", input={**task, "files": [f["path"] for f in scoped],
                                                                    "shadow_product": product},
                                       output={"files": scoped}, approved_by=f"merged by {merged_by}" if merged_by else "merged",
                                       product="opli"))
            records[-1]["shadow_product"] = product

    commits = gh.pages(f"/repos/{repo}/pulls/{number}/commits", limit=MAX_COMMITS)
    times = [(c.get("commit", {}).get("committer", {}).get("date") or "", c.get("sha")) for c in commits]

    # CI failure -> the commit that came next (when the next commit's checks no longer fail).
    if len(commits) > 1:
        tail = commits[-MAX_CI_COMMITS:]
        status = {c["sha"]: failing_checks(gh, repo, c["sha"]) for c in tail}
        for before, after in zip(tail, tail[1:]):
            bad = status.get(before["sha"]) or []
            if not bad or status.get(after["sha"]):
                continue
            fix = gh.get(f"/repos/{repo}/commits/{after['sha']}") or {}
            fix_files, _ = patch_of(fix.get("files") or [])
            if not fix_files:
                continue
            fallback = branch_provider((detail.get("head") or {}).get("ref"))
            records.append(base_record(
                repo, detail, "opli.ci_fix", after["sha"], polarity="positive",
                provider=text_provider(fix.get("commit", {}).get("message"), fallback),
                input={"repository": name, "task": task["title"], "failing_commit": before["sha"],
                       "failing_checks": bad, "message": scrub(before.get("commit", {}).get("message"), 2000)},
                output={"commit": after["sha"], "message": scrub(fix.get("commit", {}).get("message"), 2000),
                        "files": fix_files},
                approved_by="checks passed after this commit"))

    # Review comment on a hunk -> the next commit that changed that file.
    for comment in gh.pages(f"/repos/{repo}/pulls/{number}/comments", limit=500):
        who = (comment.get("user") or {}).get("login") or ""
        when = comment.get("created_at") or ""
        path = comment.get("path") or ""
        later = [sha for t, sha in times if t > when]
        for sha in later[:3]:
            fix = gh.get(f"/repos/{repo}/commits/{sha}") or {}
            touched, _ = patch_of([f for f in fix.get("files") or [] if f.get("filename") == path])
            if touched:
                fallback = branch_provider((detail.get("head") or {}).get("ref"))
                records.append(base_record(
                    repo, detail, "opli.review_fix", f"{comment.get('id')}:{sha}", polarity="positive",
                    provider=text_provider(fix.get("commit", {}).get("message"), fallback),
                    input={"repository": name, "task": task["title"], "path": path, "reviewer": who,
                           "comment": scrub(comment.get("body"), 4000), "hunk": scrub(comment.get("diff_hunk"), 6000)},
                    output={"commit": sha, "files": touched}, approved_by=f"review by {who}"))
                break
        if who in FOUNDER_LOGINS:
            records.append(_founder(repo, detail, task, comment.get("id"), comment.get("body"), path, comment.get("diff_hunk")))

    # The founder's own words on the PR (issue comments and reviews) are the highest-value rows.
    for comment in gh.pages(f"/repos/{repo}/issues/{number}/comments", limit=500):
        if (comment.get("user") or {}).get("login") in FOUNDER_LOGINS:
            records.append(_founder(repo, detail, task, comment.get("id"), comment.get("body")))
    for review in gh.pages(f"/repos/{repo}/pulls/{number}/reviews", limit=200):
        if (review.get("user") or {}).get("login") in FOUNDER_LOGINS and (review.get("body") or "").strip():
            records.append(_founder(repo, detail, task, f"review-{review.get('id')}", review.get("body"),
                                    state=review.get("state")))

    records = [r for r in records if r is not None]
    for record in records:
        record["holdout"] = holdout(record)
    return records


HUMAN_SHAPE = re.compile(r"[#*`\[\]|]|https?://|\b[0-9a-f]{12,40}\b|^(?:Merged|Final|Head|Reviewed|Repairs|Runtime)\b",
                         re.I | re.M)


def human_words(body: str | None) -> bool:
    """Every agent in this build posts under the founder's GitHub login, so the login proves
    nothing. Only a short plain comment with no agent footer, markdown, links or commit hashes
    reads as his own words; anything else is an agent's report (provider unknown, judging only)."""
    text = (body or "").strip()
    return bool(text) and len(text) <= 400 and not AGENT_MARKS.search(text) \
        and text_provider(text, "human") == "human" and not HUMAN_SHAPE.search(text)


def _founder(repo, detail, task, ref, body, path=None, hunk=None, state=None) -> dict:
    context = {**task, "path": path, "hunk": scrub(hunk, 6000) if hunk else None, "review_state": state}
    if human_words(body):
        return base_record(repo, detail, "opli.founder_correction", f"founder-{ref}", polarity="positive",
                           input=context, output={"text": scrub(body, 6000)}, approved_by="founder", provider="human")
    COUNTS.add("agent_comments_under_founder_login")
    return base_record(repo, detail, "opli.pr_comment", f"comment-{ref}", polarity="positive", input=context,
                       output={"text": scrub(body, 6000)}, approved_by="comment", provider="unknown")


REVERT = re.compile(r'Revert "(.+)"|reverts? (?:#|pull request #)(\d+)', re.I)


def reverted_numbers(prs: list[dict]) -> set[int]:
    """PR numbers that a later merged PR reverted (GitHub's revert button writes both forms)."""
    by_title = {p.get("title"): p["number"] for p in prs}
    out = set()
    for pr in prs:
        if not pr.get("merged_at"):
            continue
        for match in REVERT.finditer((pr.get("title") or "") + "\n" + (pr.get("body") or "")):
            if match.group(2):
                out.add(int(match.group(2)))
            elif match.group(1) in by_title:
                out.add(by_title[match.group(1)])
    return out


APPROVED = Path(__file__).with_name("approved-projects.json")


def approved_projects(path: Path = APPROVED) -> list[str]:
    """The founder's explicit allowlist. Nothing outside it is ever read; empty reads nothing."""
    try:
        names = json.loads(path.read_text()).get("approved") or []
    except (OSError, ValueError):
        return []
    return [n.strip() for n in names if isinstance(n, str) and n.strip()]


def repositories(gh: GitHub, org: str, only: list[str] | None, approved: list[str] | None = None) -> list[str]:
    """Only approved projects: a requested repository that is not on the allowlist is skipped.
    Entries are a name in ``org`` or a full owner/name (group-owned repositories elsewhere)."""
    def full(name: str) -> str:
        return name if "/" in name else f"{org}/{name}"
    allowed = [full(n) for n in (approved_projects() if approved is None else approved)]
    wanted = [full(n) for n in only] if only else allowed
    return [name for name in wanted if name in allowed]


def collect(gh: GitHub, org: str, out: Path, *, only=None, since: datetime | None = None,
            approved: list[str] | None = None) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    summary = {"repositories": {}, "refused": [], "records": 0, "by_task": {}}
    writer = PartWriter(out)
    for repo in repositories(gh, org, only, approved):
        try:
            prs = gh.pages(f"/repos/{repo}/pulls", {"state": "closed", "sort": "updated", "direction": "desc"})
        except urllib.error.HTTPError as error:
            summary["refused"].append({"repository": repo, "status": error.code})
            continue
        if prs is None:
            summary["refused"].append({"repository": repo, "status": 404})
            continue
        reverted = reverted_numbers(prs)
        count = 0
        for pr in prs:
            if since and (pr.get("updated_at") or "") < since.strftime("%Y-%m-%dT%H:%M:%SZ"):
                break
            # Lock PRs only move a pinned digest: no task, no learning (56% of Actions minutes).
            if (pr.get("title") or "").startswith("Lock ") or (pr.get("head") or {}).get("ref", "").startswith("lock/"):
                COUNTS.add("lock_prs_skipped")
                continue
            for record in pr_records(gh, repo, pr, reverted):
                writer.write(record)
                summary["by_task"][record["task_type"]] = summary["by_task"].get(record["task_type"], 0) + 1
                count += 1
        summary["repositories"][repo.split("/", 1)[1]] = count
        summary["records"] += count
        print(f"{repo}: {count} records ({gh.calls} API calls so far)", flush=True)
    writer.close()
    summary["parts"] = writer.names
    summary["counts"] = dict(COUNTS)
    summary["api_calls"] = gh.calls
    (out / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True))
    return summary


class PartWriter:
    """JSONL parts under PART_BYTES each (HF takes plain files of this size without LFS)."""
    def __init__(self, out: Path):
        self.out, self.names, self.handle, self.size, self.number = out, [], None, 0, 0

    def write(self, record: dict) -> None:
        line = json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n"
        if self.handle is None or self.size + len(line.encode()) > PART_BYTES:
            self.close()
            self.number += 1
            name = f"part-{self.number:04d}.jsonl"
            self.names.append(name)
            self.handle = (self.out / name).open("w")
            self.size = 0
        self.handle.write(line)
        self.size += len(line.encode())

    def close(self) -> None:
        if self.handle is not None:
            self.handle.close()
            self.handle = None


def redact(directory: Path, report: Path) -> int:
    """Replace every value gitleaks found in the written parts with [redacted]."""
    try:
        findings = json.loads(report.read_text() or "[]")
    except (OSError, ValueError):
        findings = []
    values = {}
    for finding in findings or []:
        secret = finding.get("Secret") or finding.get("Match") or ""
        name = Path(finding.get("File") or "").name
        if len(secret) >= 8 and name:
            values.setdefault(name, set()).add(secret)
    replaced = 0
    for name, secrets in values.items():
        path = directory / name
        if not path.is_file():
            continue
        lines = []
        for line in path.read_text().splitlines(keepends=True):
            for secret in secrets:
                encoded = json.dumps(secret)[1:-1]
                for form in {secret, encoded}:
                    if form in line:
                        line = line.replace(form, "[redacted]")
                        replaced += 1
            lines.append(line)
        path.write_text("".join(lines))
    summary_path = directory / "summary.json"
    if summary_path.is_file():
        summary = json.loads(summary_path.read_text())
        summary.setdefault("counts", {})["gitleaks_redacted"] = replaced
        summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True))
    return replaced


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="op", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--org", default="Tervory-USA")
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--repos", default="")
    c.add_argument("--days", type=int, default=3)
    c.add_argument("--all", action="store_true", help="backfill the whole history")
    r = sub.add_parser("redact")
    r.add_argument("--dir", type=Path, required=True)
    r.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.op == "redact":
        print(f"gitleaks values redacted: {redact(args.dir, args.report)}")
        return 0
    token = os.environ.get("GH_TOKEN", "")
    if not token:
        print("::error::GH_TOKEN is not set", file=sys.stderr)
        return 1
    since = None if args.all else datetime.now(timezone.utc) - timedelta(days=args.days)
    only = [name.strip() for name in args.repos.split(",") if name.strip()] or None
    summary = collect(GitHub(token), args.org, args.out, only=only, since=since)
    print(json.dumps({k: summary[k] for k in ("records", "by_task", "refused", "counts", "api_calls")}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
