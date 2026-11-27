import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

import trigger_payee_directory as directory
from fixtures.payee_inputs import address


@pytest.mark.asyncio
async def test_directory_requires_verified_admin_in_bound_org(clients, monkeypatch):
    f = clients
    org, project = "34", "87"
    monkeypatch.setattr(directory.trigger_signin_config, "refresh", AsyncMock())
    monkeypatch.setattr(directory.trigger_signin_config, "config", lambda _: {
        "organisations": {org: str(f.actor.tenant_id)}, "project_id": project})
    monkeypatch.setenv("TRIGGER_PAYEE_DIRECTORY_TOKEN", uuid4().hex)
    grants = [{"id": uuid4().hex, "details": {"resourceOwner": org}, "projectId": project,
               "roleKeys": ["org_admin"], "state": "USER_GRANT_STATE_ACTIVE", "userId": subject}
              for subject in f.addresses]
    verified = True

    async def provider(method, url, workspace, headers, **kwargs):
        assert workspace and headers["x-zitadel-orgid"] == org
        if method == "POST":
            assert kwargs["json"]["queries"] == [{"projectIdQuery": {"projectId": project}}]
            offset = int(kwargs["json"]["query"]["offset"])
            return {"details": {"totalResult": str(len(grants))}, "result": grants[offset:offset+1]}
        subject = url.rsplit("/", 1)[-1]
        return {"user": {"id": subject, "state": "USER_STATE_ACTIVE", "human": {
            "email": {"email": f.addresses[subject], "isEmailVerified": verified}}}}

    monkeypatch.setattr(directory.identity_oidc, "fetch", provider)
    assert await directory.admin_addresses(f.actor) == f.addresses
    verified = False
    with pytest.raises(HTTPException):
        await directory.admin_addresses(f.actor)
    verified = True
    grants[0]["details"]["resourceOwner"] = uuid4().hex
    with pytest.raises(HTTPException):
        await directory.admin_addresses(f.actor)


@pytest.mark.asyncio
async def test_wording_fails_closed_and_only_challenge_mail_has_code(monkeypatch):
    sender = SimpleNamespace(send=AsyncMock())
    monkeypatch.setattr(directory.SmtpMailer, "from_env", lambda: sender)
    monkeypatch.delenv("TRIGGER_PAYEE_NOTICE_WORDING", raising=False)
    change, code, recipient = uuid4(), uuid4().hex, address()
    with pytest.raises(HTTPException):
        await directory.notify(recipient, "verify", change, code)
    monkeypatch.setenv("TRIGGER_PAYEE_NOTICE_WORDING", json.dumps({
        "verify": {"subject": "verify", "body": "{change_id} {code}"},
        "alert": {"subject": "change", "body": "{change_id}"}}))
    await directory.notify(recipient, "verify", change, code)
    await directory.notify(recipient, "alert", change)
    verify_mail, alert = [c.args[0] for c in sender.send.await_args_list]
    assert verify_mail == {"to": recipient, "subject": "verify", "text": f"{change} {code}"}
    assert alert == {"to": recipient, "subject": "change", "text": str(change)}
