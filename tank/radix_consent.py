"""Radix active-check permission: the card shows Radix's current wording, word for word.

The admin never types the permission. Before the card is shown, Tank asks Radix for the
wording for that domain and puts its exact text in the action, so Confirm records what the
admin read. If the wording changes before Confirm, Radix refuses and a new card is needed.
"""
from __future__ import annotations

import httpx
from fastapi import HTTPException


async def prepare(action, actor):
    from command import PlannedAction, validate_action
    from main import TANK_API_KEY, app, box_region

    headers = {"X-Tank-Key": TANK_API_KEY, "X-Tervory-User": actor.user_id,
               "X-Tervory-Tenant": str(actor.tenant_id), "X-Tervory-Squad": "radix",
               "X-Tervory-Region": box_region(),
               "X-Tervory-Role": "org:admin" if actor.tenant_admin else ""}
    headers.update(__import__("trigger_signin_config").proof.get())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://tank.internal",
                                 follow_redirects=False, timeout=30) as client:
        response = await client.get("/v1/radix/passive/consent-wording", headers=headers,
                                    params={"tenant_id": str(actor.tenant_id),
                                            "domain": action.arguments["domain"]})
    if response.status_code != 200:
        raise HTTPException(response.status_code if response.status_code in {403, 404, 422} else 503,
                            "Radix could not show the permission wording")
    wording = response.json()
    if not isinstance(wording.get("text"), str) or not isinstance(wording.get("title"), str):
        raise HTTPException(503, "Radix could not show the permission wording")
    args = {**action.arguments, "consent_text": wording["text"]}
    return validate_action(PlannedAction(tool=action.tool, arguments=args), actor), wording["title"]
