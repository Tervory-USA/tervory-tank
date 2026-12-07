"""GitHub API used by the workers. Opens draft PRs, never merges."""

from __future__ import annotations

from typing import Any

import httpx

from workers.github_app import (
    TokenRejected,
    assert_installation_token,
    assert_token_response,
    installation_token_body,
    read_private_key,
    sign_app_jwt,
)

API = "https://api.github.com"
_ACCEPT = "application/vnd.github+json"


class GitHubError(RuntimeError):
    pass


def _headers(token: str) -> dict[str, str]:
    assert_installation_token(token)
    return {
        "Accept": _ACCEPT,
        "User-Agent": "tervory-workers",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }


class GitHub:
    def __init__(self, repo: str, client: httpx.AsyncClient) -> None:
        if repo.count("/") != 1:
            raise GitHubError("repo must be owner/name")
        self.repo = repo
        self.client = client

    async def _send(self, method: str, url: str, token: str, body: dict[str, Any] | None = None) -> Any:
        if not url.startswith(f"{API}/"):
            raise GitHubError("refusing a GitHub URL outside api.github.com")
        if "/merge" in url or url.rstrip("/").endswith("/merges"):
            raise GitHubError("the worker token cannot merge")
        response = await self.client.request(method, url, headers=_headers(token), json=body)
        if response.status_code >= 400:
            raise GitHubError(f"GitHub {response.status_code} on {method} {url.split('?')[0]}")
        if response.status_code == 204 or not response.content:
            return {}
        return response.json()

    async def mint_installation_token(self, *, app_id: str, installation_id: str, key_file: str) -> str:
        if not installation_id.isdigit():
            raise TokenRejected()
        jwt = sign_app_jwt(app_id, read_private_key(key_file))
        url = f"{API}/app/installations/{installation_id}/access_tokens"
        response = await self.client.post(
            url,
            headers={
                "Accept": _ACCEPT,
                "User-Agent": "tervory-workers",
                "Authorization": f"Bearer {jwt}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            json=installation_token_body(self.repo),
        )
        if response.status_code >= 400:
            raise GitHubError("GitHub refused the installation token")
        payload = response.json()
        if not isinstance(payload, dict):
            raise TokenRejected()
        # One check for the token shape and its permissions, shared with github_app:
        # the three app permissions plus metadata read only.
        return assert_token_response(payload)

    async def comment(self, token: str, number: int, body: str) -> None:
        url = f"{API}/repos/{self.repo}/issues/{number}/comments"
        await self._send("POST", url, token, {"body": body})

    async def add_label(self, token: str, number: int, label: str) -> None:
        url = f"{API}/repos/{self.repo}/issues/{number}/labels"
        await self._send("POST", url, token, {"labels": [label]})

    async def open_pulls(self, token: str, branch: str) -> list[dict[str, Any]]:
        owner = self.repo.split("/", 1)[0]
        url = f"{API}/repos/{self.repo}/pulls?state=open&head={owner}:{branch}&per_page=20"
        payload = await self._send("GET", url, token)
        if not isinstance(payload, list):
            raise GitHubError("pull list was not a list")
        return payload

    async def pull(self, token: str, number: int) -> dict[str, Any]:
        return await self._send("GET", f"{API}/repos/{self.repo}/pulls/{number}", token)

    async def mark_draft(self, token: str, node_id: str) -> None:
        result = await self._send("POST", f"{API}/graphql", token, {
            "query": "mutation($id:ID!){convertPullRequestToDraft(input:{pullRequestId:$id}){pullRequest{isDraft}}}",
            "variables": {"id": node_id},
        })
        if result.get("errors"):
            raise GitHubError("GitHub did not mark the pull request draft")

    async def create_draft(self, token: str, *, branch: str, title: str, body: str) -> dict[str, Any]:
        url = f"{API}/repos/{self.repo}/pulls"
        created = await self._send(
            "POST",
            url,
            token,
            {"title": title[:200], "head": branch, "base": "main", "body": body, "draft": True},
        )
        if not isinstance(created, dict) or created.get("draft") is not True:
            raise GitHubError("GitHub did not open a draft pull request")
        return created

    async def check_runs(self, token: str, sha: str) -> list[dict[str, Any]]:
        if not sha or any(char not in "0123456789abcdef" for char in sha.lower()) or len(sha) < 7:
            raise GitHubError("refusing to read checks for an unexpected revision")
        url = f"{API}/repos/{self.repo}/commits/{sha}/check-runs?per_page=100"
        payload = await self._send("GET", url, token)
        runs = payload.get("check_runs") if isinstance(payload, dict) else None
        if not isinstance(runs, list):
            raise GitHubError("check runs were missing")
        return runs

    async def combined_status(self, token: str, sha: str) -> str:
        url = f"{API}/repos/{self.repo}/commits/{sha}/status"
        payload = await self._send("GET", url, token)
        # Check-runs-only repositories have no legacy commit statuses. GitHub
        # returns pending/count=0 even after every Actions check has passed.
        if isinstance(payload, dict) and payload.get("total_count") == 0:
            return ""
        state = payload.get("state") if isinstance(payload, dict) else None
        return str(state or "pending")

    async def mark_ready(self, token: str, *, node_id: str, body: str, number: int) -> None:
        if not node_id or len(node_id) > 200:
            raise GitHubError("missing pull request id")
        mutation = {
            "query": (
                "mutation($id:ID!){markPullRequestReadyForReview(input:{pullRequestId:$id})"
                "{pullRequest{isDraft number url}}}"
            ),
            "variables": {"id": node_id},
        }
        if "mergePullRequest" in mutation["query"]:
            raise GitHubError("the worker token cannot merge")
        result = await self._send("POST", f"{API}/graphql", token, mutation)
        errors = result.get("errors") if isinstance(result, dict) else None
        if errors:
            raise GitHubError("GitHub did not mark the pull request ready")
        url = f"{API}/repos/{self.repo}/pulls/{number}"
        await self._send("PATCH", url, token, {"body": body})


def ci_state(check_runs: list[dict[str, Any]], combined: str) -> str:
    """pending, green, or red. No checks yet is pending, so a draft is not marked ready early."""
    if not check_runs and combined in {"", "pending"}:
        return "pending"
    for run in check_runs:
        status = str(run.get("status") or "")
        if status != "completed":
            return "pending"
        conclusion = str(run.get("conclusion") or "")
        if conclusion in {"failure", "cancelled", "timed_out", "action_required", "stale", "startup_failure"}:
            return "red"
        if conclusion not in {"success", "skipped", "neutral"}:
            return "pending"
    if combined == "failure" or combined == "error":
        return "red"
    if combined == "pending":
        return "pending"
    successes = [run for run in check_runs if run.get("conclusion") == "success"]
    if successes or combined == "success":
        return "green"
    return "pending"


def ready_body(summary: str) -> str:
    text = summary.strip()
    if text.lower().startswith("ready for review"):
        return text + "\n"
    return "ready for review\n\n" + text + "\n"

