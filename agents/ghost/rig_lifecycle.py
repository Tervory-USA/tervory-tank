"""Rig profile of Autumbra's isolated lifecycle; no second Coolify client."""
from __future__ import annotations

import os
from pathlib import Path
from uuid import UUID

import asyncio
import re
from typing import Any

from fastapi import Request

from agents.tisan.promotion import Coolify, CoolifyUnknown, Refused, identifier
from .enforce_lifecycle import now_iso

_LIFECYCLE_LOCK = asyncio.Lock()

SETTINGS = tuple('RIG_COOLIFY_' + suffix for suffix in (
    'URL', 'TOKEN', 'PROJECT_UUID', 'SERVER_UUID', 'ENVIRONMENT', 'GITHUB_APP_UUID'))
COMPOSE = '/agents/rig/docker-compose.room.yml'


def tenant(value):
    return str(UUID(str(value)))


def room_name(value):
    return 'rig-room-' + tenant(value)


def plan_create(value, *, existing_count=0, cap=None):
    owner = tenant(value)
    return {'action': 'create_room', 'tenant_id': owner, 'project': room_name(owner),
            'storage_prefix': 'us-east/' + owner + '/',
            'volume': room_name(owner) + '-data', 'database_volume': room_name(owner) + '-postgres',
            'network': {'name': room_name(owner) + '-private', 'internal': True},
            'compose': COMPOSE, 'shared_services': ['brain', 'browser', '3D'],
            'data_retained_on_destroy': True}


def plan_destroy(value):
    return {**plan_create(value), 'action': 'destroy_room'}


def receipt_for(plan, *, outcome='planned'):
    return {**plan, 'at': now_iso(), 'outcome': outcome, 'product': 'Rig',
            'api_base': 'https://rig.tervory.com/v1/rig/rooms/' + plan['tenant_id'],
            'secret_value_present': False}


class CoolifyRigBackend:
    prefix = 'rig-room'
    create_options = {'is_raw_compose_deployment_enabled': True}
    delete_connected_networks = 'false'  # Never remove the shared Rig corridor.
    compose_location = COMPOSE
    description_prefix = 'rig-room:'
    compose_path = (Path(__file__).parents[1] / 'rig/docker-compose.room.yml'
                    if (Path(__file__).parents[1] / 'rig/docker-compose.room.yml').exists()
                    else Path('/app/ghost/docker-compose.room.yml'))
    settings_names = SETTINGS
    project_name = staticmethod(room_name)
    plan_create = staticmethod(plan_create)
    plan_destroy = staticmethod(plan_destroy)
    receipt_for = staticmethod(receipt_for)

    @staticmethod
    def settings_for(plan):
        return {'RIG_ROOM_TENANT': plan['tenant_id'], 'RIG_ROOM_NAME': plan['project'],
                'RIG_ROOM_DATA_VOLUME': plan['volume'],
                'RIG_ROOM_DB_VOLUME': plan['database_volume'],
                'RIG_ROOM_NETWORK': plan['network']['name']}

    def __init__(self, coolify: Coolify, *, project: str, server: str,
                 environment: str, github_app: str):
        self.coolify = coolify
        self.project, self.server = identifier(project), identifier(server)
        self.environment, self.github_app = environment, identifier(github_app)

    @classmethod
    def from_env(cls, http):
        return cls(Coolify(http, os.environ[cls.settings_names[0]],
                           os.environ[cls.settings_names[1]],
                           url_setting=cls.settings_names[0], token_setting=cls.settings_names[1]),
                   project=os.environ[cls.settings_names[2]],
                   server=os.environ[cls.settings_names[3]],
                   environment=os.environ[cls.settings_names[4]],
                   github_app=os.environ[cls.settings_names[5]])

    async def _applications(self):
        rows = await self.coolify.call("GET", "/applications", allow_list=True)
        if not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get("name"), str) for row in rows):
            raise Refused("Coolify application list unavailable")
        return rows

    async def list(self) -> list[dict[str, str]]:
        result = []
        for row in await self._applications():
            if re.fullmatch(re.escape(self.prefix) + r"-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", row["name"]):
                result.append({"name": row["name"], "uuid": identifier(row.get("uuid", "")),
                               "status": str(row.get("status") or "unknown"),
                               **{key: row.get(key) for key in ("description", "git_repository", "build_pack", "docker_compose_location")}})
        return result

    async def create_plan(self, tenant_id: str) -> dict[str, Any]:
        name = self.project_name(tenant_id)
        rows = await self._applications()
        if any(row["name"] == name for row in rows):
            raise Refused("Enforce project already exists")
        count = sum(row["name"].startswith(self.prefix) for row in rows)
        return self.plan_create(tenant_id.lower(), existing_count=count, cap=None)

    @classmethod
    def founder_fills(cls, plan: dict[str, Any]) -> list[str]:
        names = set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)[^}]*\}", cls.compose_path.read_text()))
        return sorted(names - cls.settings_for(plan).keys())

    async def create(self, plan: dict[str, Any]) -> dict[str, Any]:
        # Watch runs one worker; serialize the count/check/write across requests.
        async with _LIFECYCLE_LOCK:
            return await self._create(plan)

    async def _create(self, plan: dict[str, Any]) -> dict[str, Any]:
        # Re-plan at the write boundary: neither a body count nor a stale plan is authority.
        plan = await self.create_plan(plan["tenant_id"])
        receipt = self.receipt_for(plan)
        receipt["founder_fills"] = self.founder_fills(plan)
        mutated = False
        try:
            created = await self.coolify.call("POST", "/applications/private-github-app", mutation=True,
                json={"project_uuid": self.project, "server_uuid": self.server,
                      "environment_name": self.environment, "github_app_uuid": self.github_app,
                      "git_repository": "https://github.com/Tervory-AI/tervory-tank.git",
                      "git_branch": "main", "build_pack": "dockercompose", "name": plan["project"],
                      "description": self.description_prefix + plan["tenant_id"],
                      "docker_compose_location": self.compose_location,
                      "instant_deploy": False, "is_auto_deploy_enabled": False, **self.create_options})
            try:
                app_uuid = identifier(created.get("uuid", ""))
            except (ValueError, TypeError):
                raise CoolifyUnknown("Coolify mutation outcome unknown") from None
            mutated = True
            receipt["uuid"] = app_uuid
            await self.coolify.call("PATCH", f"/applications/{app_uuid}/envs/bulk",
                mutation=True, discard_response=True,
                json={"data": [{"key": key, "value": value, "is_preview": False,
                                "is_buildtime": True, "is_runtime": True, "is_literal": True}
                               for key, value in self.settings_for(plan).items()]})
            receipt["outcome"] = "created"
        except CoolifyUnknown:
            receipt["outcome"] = "unknown"
        except Refused:
            # The resource may exist even when its four settings could not be written.
            receipt["outcome"] = "created_unconfigured" if mutated else "refused"
        return receipt

    async def destroy(self, plan: dict[str, Any]) -> dict[str, Any]:
        async with _LIFECYCLE_LOCK:
            return await self._destroy(plan)

    async def _destroy(self, plan: dict[str, Any]) -> dict[str, Any]:
        plan = self.plan_destroy(plan["tenant_id"].lower())
        matches = [row for row in await self.list() if row["name"] == plan["project"]]
        if len(matches) > 1:
            raise Refused("Enforce project name is not unique")
        if not matches:
            return self.receipt_for(plan, outcome="absent")
        target = matches[0]
        repository = target.get("git_repository")
        own_repository = (isinstance(repository, str) and repository.lower().removeprefix("https://github.com/").removesuffix(".git") == "tervory-ai/tervory-tank")
        if (target.get("description") != self.description_prefix + plan["tenant_id"]
                or target.get("build_pack") != "dockercompose"
                or target.get("docker_compose_location") != self.compose_location
                or not own_repository):
            raise Refused("Enforce resource was not created by Autumbra")
        receipt = self.receipt_for(plan)
        receipt["uuid"] = matches[0]["uuid"]
        try:
            await self.coolify.call("DELETE", "/applications/" + matches[0]["uuid"],
                mutation=True, discard_response=True,
                params={"delete_configurations": "true", "delete_volumes": "false",
                        "delete_connected_networks": self.delete_connected_networks, "docker_cleanup": "false"})
            receipt["outcome"] = "destroyed"
        except CoolifyUnknown:
            receipt["outcome"] = "unknown"
        return receipt


def register(app, authenticate):
    """Register on the existing one-worker, no-ingress lifecycle service only."""
    import httpx
    from fastapi import Depends, HTTPException

    @app.api_route('/rig/rooms/{action}', methods=['POST'], dependencies=[Depends(authenticate)])
    async def lifecycle(action: str, request: Request):
        if action not in {'create', 'list', 'destroy'}:
            raise HTTPException(404, 'Unknown room operation.')
        try:
            data = await request.json()
            if set(data) != {'tenant_id'}:
                raise ValueError()
            owner = tenant(data['tenant_id'])
            if not all(os.environ.get(name, '').strip() for name in SETTINGS):
                raise HTTPException(503, 'Rig Coolify settings are not configured.')
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as http:
                backend = CoolifyRigBackend.from_env(http)
                if action == 'list':
                    return {'applications': [row for row in await backend.list() if row['name'] == room_name(owner)]}
                plan = plan_create(owner) if action == 'create' else plan_destroy(owner)
                receipt = await getattr(backend, action)(plan)
                return {'plan': plan, 'receipt': receipt}
        except (ValueError, TypeError, KeyError, Refused):
            raise HTTPException(422, 'Rig room operation refused; check Coolify before repeating.') from None
