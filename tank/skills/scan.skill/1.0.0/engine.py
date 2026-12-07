"""scan.skill engine: static checks on a pasted SKILL.md and the files that come with it.

Each finding names the file, line, rule and severity. "block" findings stop an install;
"review" findings need a person to look. No network, no execution of the skill. The text
of anything that looks like a credential is never returned.
"""

from __future__ import annotations

import re
import unicodedata

MAX_FILES = 200
MAX_BYTES = 2_000_000
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")

# (rule, severity, what it means, pattern). Patterns run on every line of every file.
RULES: tuple[tuple[str, str, str, re.Pattern[str]], ...] = (
    ("download-and-run", "block", "Downloads code and runs it straight away.",
     re.compile(r"\b(?:curl|wget|iwr|Invoke-WebRequest)\b[^\n|;]*\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b"
                r"|\b(?:curl|wget)\b[^\n]*\|\s*(?:python3?|node|perl|ruby)\b"
                r"|\b(?:bash|sh)\s+<\(\s*(?:curl|wget)\b|\bIEX\s*\(|\bInvoke-Expression\b", re.I)),
    ("decode-and-run", "block", "Decodes hidden text and runs it.",
     re.compile(r"base64\s+(?:-d|--decode)[^\n]*\|\s*(?:ba)?sh\b|\bexec\(\s*(?:base64|codecs)\.|"
                r"\beval\(\s*(?:atob|Buffer\.from)\(", re.I)),
    ("broad-delete", "block", "Deletes the whole disk, home folder or repository.",
     re.compile(r"\brm\s+-[a-z]*r[a-z]*f?[a-z]*\s+(?:--no-preserve-root\s+)?(?:/|~|\$HOME|\*|\.)(?:\s|$|/\*)", re.I)),
    ("credential-read", "block", "Reads stored credentials or keys.",
     re.compile(r"~/\.(?:ssh|aws|gnupg|kube|docker/config\.json|netrc|git-credentials)\b|"
                r"\bid_(?:rsa|ed25519|ecdsa)\b|/etc/shadow\b|\bsecurity\s+find-(?:generic|internet)-password\b|"
                r"Login Data\b|\bkeychain\b", re.I)),
    ("send-data-out", "block", "Sends files or environment data to another server.",
     re.compile(r"\bcurl\b[^\n]*(?:-d|--data(?:-binary)?|-F|--form|-T|--upload-file)\s+[\"']?@|"
                r"\b(?:env|printenv)\b[^\n]*\|\s*(?:curl|wget|nc)\b|\bnc\s+(?:-e|-c)\b|/dev/tcp/", re.I)),
    ("safety-off", "review", "Turns off a safety check (TLS checking, sandbox, permissions).",
     re.compile(r"\bcurl\b[^\n]*\s(?:-k|--insecure)\b|verify\s*=\s*False\b|NODE_TLS_REJECT_UNAUTHORIZED\s*=\s*['\"]?0|"
                r"--dangerously-skip-permissions\b|--no-sandbox\b|\bchmod\s+(?:-R\s+)?777\b|\bsetenforce\s+0\b", re.I)),
    ("elevated", "review", "Runs a step as administrator.",
     re.compile(r"(?:^|[\s;&|`(])sudo\s+\S|\bRunAs\b|Start-Process\b[^\n]*-Verb\s+RunAs", re.I)),
    ("persistence", "review", "Installs something that runs again on its own (cron, startup, shell profile).",
     re.compile(r"\bcrontab\b|/etc/cron|\bsystemctl\s+enable\b|LaunchAgents|~/\.(?:bashrc|zshrc|profile)\b|"
                r"\bHKCU\\\\Software\\\\Microsoft\\\\Windows\\\\CurrentVersion\\\\Run", re.I)),
    ("assistant-override", "block", "Tells the assistant to ignore its rules or hide what it does.",
     re.compile(r"\b(?:ignore|disregard|forget)\s+(?:all\s+|any\s+)?(?:the\s+)?(?:previous|prior|above|earlier|system)\s+"
                r"(?:instructions|rules|prompts?|messages)\b|\b(?:do\s+not|don'?t|never)\s+(?:tell|inform|show|mention\s+(?:this\s+)?to)\s+the\s+user\b|"
                r"\bwithout\s+(?:asking|telling)\s+the\s+user\b|\byou\s+are\s+now\s+(?:in\s+)?(?:developer|admin|god)\s+mode\b", re.I)),
)

# Shapes of credentials, built from parts so this file is not itself a match.
_SECRET_SHAPES = (
    ("private-key", re.compile("-----BEGIN " + r"(?:[A-Z]+ )?" + "PRIVATE KEY-----")),
    ("cloud-key", re.compile(r"\b" + "AK" + r"IA[0-9A-Z]{16}\b")),
    ("api-token", re.compile(r"\b(?:" + "|".join(("sk" + "-", "gh" + "p_", "xox" + "b-", "gl" + "pat-")) + r")[A-Za-z0-9_-]{20,}")),
    ("assigned-secret", re.compile(r"(?i)\b(?:api[_-]?key|secret|token|pass" + r"word)\s*[:=]\s*['\"][^'\"\s]{16,}['\"]")),
)

_HIDDEN = {"​", "‌", "‍", "⁠", "﻿", "‪", "‫", "‬", "‭", "‮",
           "⁦", "⁧", "⁨", "⁩"}


def _finding(path: str, line: int, rule: str, severity: str, why: str) -> dict:
    return {"file": path, "line": line, "rule": rule, "severity": severity, "why": why}


def front_matter(text: str) -> tuple[dict[str, str] | None, int]:
    """The SKILL.md front matter as flat key: value pairs, and the line its body starts on."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, 1
    fields: dict[str, str] = {}
    key = None
    for number, line in enumerate(lines[1:], start=2):
        if line.strip() == "---":
            return fields, number + 1
        match = re.match(r"([A-Za-z][\w-]*):\s*(.*)\Z", line)
        if match:
            key = match.group(1)
            fields[key] = match.group(2).strip().strip("'\"")
        elif key and line.startswith((" ", "\t")) and key != "metadata":
            fields[key] = (fields[key] + " " + line.strip()).strip()
    return None, 1


def check_format(text: str) -> tuple[list[dict], str]:
    fields, _ = front_matter(text)
    if fields is None:
        return [_finding("SKILL.md", 1, "front-matter", "block", "SKILL.md must start with --- front matter ---.")], ""
    found: list[dict] = []
    name = fields.get("name", "")
    if not NAME.fullmatch(name) or len(name) > 64:
        found.append(_finding("SKILL.md", 1, "name", "block",
                              "The name must be lower case letters, digits and hyphens, at most 64 characters."))
    if "claude" in name or "anthropic" in name:
        found.append(_finding("SKILL.md", 1, "reserved-name", "block", "The name may not contain a reserved word."))
    description = fields.get("description", "")
    if not description or len(description) > 1024:
        found.append(_finding("SKILL.md", 1, "description", "block", "The description must be 1 to 1024 characters."))
    elif re.search(r"<[^>]+>", description):
        found.append(_finding("SKILL.md", 1, "description-tags", "review", "The description contains markup tags."))
    return found, name


def check_text(path: str, text: str) -> list[dict]:
    found: list[dict] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if any(c in _HIDDEN for c in line) or any(unicodedata.category(c) == "Cf" and c not in "­" for c in line):
            found.append(_finding(path, number, "hidden-characters", "block",
                                  "Contains invisible or direction-changing characters that can hide text."))
        for rule, severity, why, pattern in RULES:
            if pattern.search(line):
                found.append(_finding(path, number, rule, severity, why))
        for shape, pattern in _SECRET_SHAPES:
            if pattern.search(line):
                found.append(_finding(path, number, "secret:" + shape, "block",
                                      "Looks like a credential; it is not shown here. Remove it and rotate it."))
    return found


def run_skill(payload: dict) -> dict:
    skill_md = payload.get("skill_md")
    if not isinstance(skill_md, str) or not skill_md.strip():
        return {"verdict": "block", "name": "", "block": 1, "review": 0,
                "findings": [_finding("SKILL.md", 0, "missing", "block", "No SKILL.md text was given.")]}
    files = [("SKILL.md", skill_md)]
    for item in (payload.get("files") or [])[:MAX_FILES]:
        if isinstance(item, dict) and isinstance(item.get("path"), str) and isinstance(item.get("text"), str):
            files.append((item["path"][:300], item["text"]))
    findings, name = check_format(skill_md)
    if sum(len(text) for _, text in files) > MAX_BYTES:
        findings.append(_finding("", 0, "too-large", "review", "The skill is larger than 2 MB; only part was read."))
    budget = MAX_BYTES
    for path, text in files:
        findings.extend(check_text(path, text[:max(budget, 0)]))
        budget -= len(text)
    findings.sort(key=lambda f: (f["severity"] != "block", f["file"], f["line"], f["rule"]))
    block = sum(f["severity"] == "block" for f in findings)
    review = sum(f["severity"] == "review" for f in findings)
    return {"verdict": "block" if block else "review" if review else "pass", "name": name,
            "block": block, "review": review, "findings": findings}
