"""GitHub on the user's repository; reuse worker API and branch guards."""
from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

from workers.github_api import API, GitHub, GitHubError
from workers.github_app import assert_push_branch


class UserGitHub(GitHub):
    async def _send(self, method, url, token, body=None):
        parsed = urlsplit(url)
        path = unquote(parsed.path)
        prefix = f'/repos/{self.repo}'
        if (parsed.scheme != 'https' or parsed.netloc != 'api.github.com' or parsed.fragment
                or not (path == prefix or path.startswith(prefix + '/'))
                or any(part in {'.', '..'} for part in path.split('/'))):
            raise GitHubError('GitHub operation refused')
        if any(part in {'merge', 'merges', 'merge-upstream'} for part in path[len(prefix):].split('/')):
            raise GitHubError('GitHub operation refused')
        if not re.fullmatch(r'(?:github_pat_|gh[pous]_)[A-Za-z0-9_]+', token):
            raise GitHubError('Named GitHub credential refused')
        response = await self.client.request(method, url, json=body, headers={
            'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json',
            'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'tervory-workers',
        })
        if response.status_code >= 400:
            raise GitHubError(f'GitHub refused operation ({response.status_code})')
        return response.json() if response.content else {}

    async def default_branch(self, token):
        repo = await self._send('GET', f'{API}/repos/{self.repo}', token)
        branch = repo.get('default_branch', '')
        if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_./-]{0,199}', branch) or '..' in branch:
            raise GitHubError('Repository default branch refused')
        if repo.get('permissions', {}).get('push') is not True:
            raise GitHubError('This credential cannot write the selected repository')
        return branch

    async def draft(self, token, branch, base, title):
        assert_push_branch(branch)
        created = await self._send('POST', f'{API}/repos/{self.repo}/pulls', token, {
            'head': branch, 'base': base, 'title': title[:200], 'draft': True,
            'body': 'Background task completed. See the Tervory receipt for model usage. Review before merging.',
        })
        if not isinstance(created, dict) or created.get('draft') is not True:
            raise GitHubError('GitHub did not acknowledge a draft pull request')
        return created

    async def ready(self, token, branch, base, title):
        """A session's pull request: opened ready for review, never merged here."""
        assert_push_branch(branch)
        created = await self._send('POST', f'{API}/repos/{self.repo}/pulls', token, {
            'head': branch, 'base': base, 'title': title[:200], 'draft': False,
            'body': 'Opened from an OPLI session; every change was accepted by its owner. See the Tervory receipt for model usage.',
        })
        if not isinstance(created, dict) or created.get('draft') is not False or not isinstance(created.get('number'), int):
            raise GitHubError('GitHub did not acknowledge a ready pull request')
        return created
