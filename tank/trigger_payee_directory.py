"""Resolve current store administrators and deliver approved security notices."""

import json
import os
import re
import smtplib
from email.errors import MessageError
from email.headerregistry import Address

from fastapi import HTTPException

import identity_oidc
import trigger_signin_config
from trigger_bot_shared import SmtpMailer


async def admin_addresses(actor) -> dict[str, str]:
    credential = os.environ.get("TRIGGER_PAYEE_DIRECTORY_TOKEN")
    if not credential:
        raise HTTPException(503)
    await trigger_signin_config.refresh()
    config = trigger_signin_config.config("us-east")
    orgs = [org for org, tenant in config["organisations"].items() if str(tenant) == str(actor.tenant_id)]
    if len(orgs) != 1:
        raise HTTPException(403)
    org = orgs[0]
    project = config["project_id"]
    headers = {"authorization": "Bearer " + credential, "x-zitadel-orgid": org}

    async def request(method, path, **kwargs):
        return await identity_oidc.fetch(method, trigger_signin_config.ISSUER + path,
                                        workspace=True, headers=headers, **kwargs)

    addresses = {}
    seen = set()
    try:
        while True:
            page = await request("POST", "/management/v1/users/grants/_search", json={
                "query": {"offset": str(len(seen)), "limit": 100, "asc": True},
                "queries": [{"projectIdQuery": {"projectId": project}}],
            })
            total = int(page["details"].get("totalResult", 0))
            grants = page.get("result", [])
            if not isinstance(grants, list) or (not grants and len(seen) < total):
                raise ValueError
            for grant in grants:
                if (grant["id"] in seen or grant["projectId"] != project
                        or grant["details"]["resourceOwner"] != org):
                    raise ValueError
                seen.add(grant["id"])
                if grant["state"] != "USER_GRANT_STATE_ACTIVE" or "org_admin" not in grant["roleKeys"]:
                    continue
                subject = grant["userId"]
                if not re.fullmatch(r"[A-Za-z0-9_-]+", subject):
                    raise ValueError
                user = (await request("GET", "/management/v1/users/" + subject))["user"]
                if user["id"] != subject:
                    raise ValueError
                if subject == actor.user_id and user["state"] != "USER_STATE_ACTIVE":
                    raise HTTPException(403)
                mail = user["human"]["email"]
                address = Address(addr_spec=mail["email"])
                if mail.get("isEmailVerified") is not True or not address.domain or not address.username:
                    raise ValueError
                addresses[subject] = address.addr_spec
            if len(seen) == total:
                break
            if len(seen) > total:
                raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, MessageError):
        raise HTTPException(503) from None
    if actor.user_id not in addresses:
        raise HTTPException(403)
    return addresses


async def notify(address: str, purpose: str, change_id, code: str | None = None) -> None:
    try:
        template = json.loads(os.environ.get("TRIGGER_PAYEE_NOTICE_WORDING") or "{}")[purpose]
        subject, body = template["subject"], template["body"]
        if (not isinstance(subject, str) or not subject.strip() or "\n" in subject or "\r" in subject
                or not isinstance(body, str) or "{change_id}" not in body
                or (purpose == "verify" and (not code or "{code}" not in body))):
            raise ValueError
        body = body.replace("{change_id}", str(change_id))
        if code is not None:
            body = body.replace("{code}", code)
        sender = SmtpMailer.from_env()
        if sender is None:
            raise ValueError
        await sender.send({"to": address, "subject": subject, "text": body})
    except (ValueError, TypeError, KeyError, RuntimeError, OSError, smtplib.SMTPException):
        raise HTTPException(503) from None
