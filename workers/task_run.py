"""The result line a sealed task container prints, and the git identity it commits with."""

from __future__ import annotations

import json
from dataclasses import dataclass, field


@dataclass
class Outcome:
    status: str
    pr_url: str | None = None
    pr_number: int | None = None
    node_id: str | None = None
    sha: str | None = None
    minutes: float = 0
    cost_usd: float = 0
    ledger_ids: list[str] = field(default_factory=list)
    runtime: str = ""
    detail: str = ""

    def line(self) -> str:
        payload = {
            "status": self.status,
            "pr_url": self.pr_url,
            "pr_number": self.pr_number,
            "node_id": self.node_id,
            "sha": self.sha,
            "minutes": round(self.minutes, 2),
            "cost_usd": round(self.cost_usd, 6),
            "ledger_ids": self.ledger_ids,
            "runtime": self.runtime,
            "detail": self.detail,
        }
        return "WORKER_RESULT " + json.dumps(payload, sort_keys=True)


def parse_result(stdout: str) -> Outcome | None:
    for line in reversed(stdout.splitlines()):
        if line.startswith("WORKER_RESULT "):
            data = json.loads(line[len("WORKER_RESULT ") :])
            return Outcome(
                status=str(data.get("status") or "failed"),
                pr_url=data.get("pr_url"),
                pr_number=data.get("pr_number"),
                node_id=data.get("node_id"),
                sha=data.get("sha"),
                minutes=float(data.get("minutes") or 0),
                cost_usd=float(data.get("cost_usd") or 0),
                ledger_ids=list(data.get("ledger_ids") or []),
                runtime=str(data.get("runtime") or ""),
                detail=str(data.get("detail") or ""),
            )
    return None


def git_identity() -> list[list[str]]:
    return [
        ["git", "config", "user.name", "Tervory Worker"],
        ["git", "config", "user.email", "worker@tervory.invalid"],
    ]
