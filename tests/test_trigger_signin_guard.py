import sys
from types import SimpleNamespace

import httpx
import pytest
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.requests import Request
from fastapi import HTTPException

import identity_oidc as oidc
import personal_tokens
import trigger_signin_config as registry
from trigger_signin_guard import TriggerSigninMiddleware
from trigger_signin_fakes import Provider, CLIENT, ORG, SUB, install_registry

TENANT = '00000000-0000-0000-0000-000000000011'
OTHER = '00000000-0000-0000-0000-000000000012'
WEB_CLIENT = '456@tervory'


@pytest.fixture(params=['us-east', 'za'])
def boundary(monkeypatch, request):
    runtime = SimpleNamespace(TANK_API_KEY='dummy-workspace-service', box_region=lambda: request.param)
    monkeypatch.setitem(sys.modules, 'main', runtime)
    web = Provider('us-east')
    web.claims['aud'] = WEB_CLIENT
    local = Provider(request.param)
    install_registry(monkeypatch, [web, local], {ORG: TENANT, '99999': OTHER}, workspace_client=WEB_CLIENT)
    local.private = web.private
    local.keys = [local.jwk()]
    providers = {'auth.tervory.com': web}
    monkeypatch.setenv('TRIGGER_SIGNIN_ISSUER', local.issuer)
    monkeypatch.setenv('TRIGGER_SIGNIN_CLIENT_ID', CLIENT)
    monkeypatch.setenv('TRIGGER_SIGNIN_WORKSPACE_CLIENT_ID', WEB_CLIENT)
    monkeypatch.setattr(oidc, 'http_client', lambda: httpx.AsyncClient(
        transport=httpx.MockTransport(lambda incoming: providers[incoming.url.host](incoming))))
    oidc._cache.clear()

    async def terminal(scope, receive, send):
        headers = Headers(scope=scope)
        identity = scope['state']['trigger_signin']
        await JSONResponse({'user_id': identity['user_id'], 'tenant_id': str(identity['tenant_id']),
                            'tenant_admin': identity['tenant_admin'], 'role': headers.get('x-tervory-role')})(scope, receive, send)

    headers = {'x-tank-key': runtime.TANK_API_KEY, 'x-tervory-user': SUB, 'x-tervory-tenant': TENANT,
               'x-trigger-signin-org': ORG}
    yield TriggerSigninMiddleware(terminal), web, local, headers
    oidc._cache.clear()


@pytest.mark.asyncio
async def test_workspace_token_is_required_and_verified_on_both_boxes(boundary):
    app, provider, _, headers = boundary
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://offline') as client:
        assert (await client.get('/', headers=headers)).status_code == 401
        assert provider.calls == []
        result = await client.get('/', headers={**headers, 'x-trigger-signin-token': provider.token()})
    assert result.status_code == 200
    assert result.json() == {'user_id': SUB, 'tenant_id': TENANT, 'tenant_admin': True, 'role': 'org:admin'}


@pytest.mark.asyncio
@pytest.mark.parametrize('change', [{'aud': CLIENT}, {'iss': 'https://retired.example.invalid'}, {'exp': 1}])
async def test_other_audience_issuer_and_expired_tokens_are_refused(boundary, change):
    app, provider, _, headers = boundary
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://offline') as client:
        result = await client.get('/', headers={**headers, 'x-trigger-signin-token': provider.token(**change)})
    assert result.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize('change', [{'x-tervory-user': 'another-subject'}, {'x-tervory-tenant': OTHER}, {'x-tervory-admin': 'another-subject'}])
async def test_identity_headers_cannot_override_the_verified_subject_or_tenant(boundary, change):
    app, provider, _, headers = boundary
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://offline') as client:
        result = await client.get('/', headers={**headers, **change, 'x-trigger-signin-token': provider.token()})
    assert result.status_code == 403


@pytest.mark.asyncio
async def test_metadata_names_email_and_foreign_project_roles_never_grant_admin(boundary):
    app, provider, _, headers = boundary
    claims = {oidc.ROLES_CLAIM: {'member': {ORG: 'Tervory'}}, 'email': 'synthetic@example.invalid',
              'name': 'Founder', 'metadata': {'founder': True, 'role': 'org_admin'},
              'urn:zitadel:iam:org:project:unrelated:roles': {'org_admin': {ORG: 'Tervory'}}}
    token = provider.token(**claims)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://offline') as client:
        result = await client.get('/', headers={**headers, 'x-trigger-signin-token': token})
        forged = await client.get('/', headers={**headers, 'x-trigger-signin-token': token, 'x-tervory-role': 'org:admin'})
        founder = await client.get('/', headers={**headers, 'x-trigger-signin-token': token, 'x-tervory-admin': SUB})
    assert result.status_code == 200 and result.json()['tenant_admin'] is False
    assert forged.status_code == founder.status_code == 403


@pytest.mark.asyncio
async def test_organisation_switch_needs_a_signed_project_grant(boundary):
    app, provider, _, headers = boundary
    other = {**headers, 'x-trigger-signin-org': '99999', 'x-tervory-tenant': OTHER}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://offline') as client:
        refused = await client.get('/', headers={**other, 'x-trigger-signin-token': provider.token()})
        token = provider.token(**{oidc.ROLES_CLAIM: {'member': {ORG: 'Tervory', '99999': 'Another organisation'}}})
        accepted = await client.get('/', headers={**other, 'x-trigger-signin-token': token})
    assert refused.status_code == 403
    assert accepted.status_code == 200 and accepted.json()['tenant_id'] == OTHER
    assert accepted.json()['user_id'] == SUB and accepted.json()['tenant_admin'] is False


@pytest.mark.asyncio
async def test_regional_and_workspace_key_caches_and_audiences_stay_separate(boundary):
    _, web, local, _ = boundary
    assert (await oidc.verify(local.token()))['aud'] == CLIENT
    assert (await oidc.verify(web.token(), workspace=True))['aud'] == WEB_CLIENT
    with pytest.raises(oidc.IdentityError):
        await oidc.verify(local.token(), workspace=True)
    with pytest.raises(oidc.IdentityError):
        await oidc.verify(web.token())


@pytest.mark.asyncio
async def test_narrow_za_sessions_key_requires_native_proof_and_cannot_mint(boundary, monkeypatch):
    _, provider, _, headers = boundary
    region = sys.modules['main'].box_region()
    monkeypatch.setenv('TRIGGER_SIGNIN_SESSIONS_KEY', 'offline-own-sessions')
    records = {name: {**record, 'founders': [SUB]} for name, record in registry._records.items()}
    monkeypatch.setattr(registry, '_records', records)

    async def terminal(scope, receive, send):
        request = Request(scope)
        try:
            actor = await (personal_tokens.sign_in_actor(request) if request.method == 'GET'
                           else personal_tokens.workspace_actor(request))
            response = JSONResponse({'user_id': actor.user_id, 'founder': actor.founder})
        except HTTPException as error:
            response = JSONResponse({'detail': error.detail}, status_code=error.status_code)
        await response(scope, receive, send)

    presented = {**headers, 'x-tank-key': 'offline-own-sessions'}
    app = TriggerSigninMiddleware(terminal)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://offline') as client:
        assert (await client.get('/v1/personal-tokens', headers=presented)).status_code == 401
        verified = {**presented, 'x-trigger-signin-token': provider.token()}
        listed = await client.get('/v1/personal-tokens', headers=verified)
        assert listed.status_code == (200 if region == 'za' else 401)
        if region == 'za':
            assert listed.json() == {'user_id': SUB, 'founder': True}
        assert (await client.post('/v1/personal-tokens', headers=verified)).status_code == 401
        forged = {**verified, 'x-tervory-user': 'another-subject'}
        assert (await client.get('/v1/personal-tokens', headers=forged)).status_code == 403


@pytest.mark.asyncio
async def test_tisan_callback_key_cannot_attest_an_unsigned_founder(boundary, monkeypatch):
    app, provider, _, headers = boundary
    monkeypatch.setenv('TANK_KEY_TISAN', 'dummy-tisan-callback')
    callback = {**headers, 'x-tank-key': 'dummy-tisan-callback'}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://offline') as client:
        assert (await client.get('/', headers=callback)).status_code == 401
        result = await client.get('/', headers={**callback, 'x-trigger-signin-token': provider.token()})
    assert result.status_code == 200
    assert result.json()['user_id'] == SUB


@pytest.mark.asyncio
async def test_personal_token_wrong_region_keeps_forbidden_status(boundary, monkeypatch):
    app, _, _, headers = boundary
    async def wrong_region(*args, **kwargs):
        raise HTTPException(403, 'Personal token belongs to another box')
    monkeypatch.setattr(personal_tokens, 'bearer_identity', wrong_region)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://offline') as client:
        result = await client.get('/', headers={**headers, 'authorization': 'Bearer dummy-wrong-region'})
    assert result.status_code == 403


@pytest.mark.asyncio
async def test_member_assertion_caps_native_admin_role(boundary):
    from command_tools._user_assertion import SignedUser
    app, provider, _, headers = boundary

    async def with_assertion(scope, receive, send):
        scope.setdefault("state", {})["tank_signed_actor"] = SignedUser(TENANT, SUB, "member")
        await app(scope, receive, send)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=with_assertion), base_url="http://offline") as client:
        response = await client.get("/", headers={**headers, "x-trigger-signin-token": provider.token()})
    assert response.status_code == 200
    assert response.json() == {"user_id": SUB, "tenant_id": TENANT, "tenant_admin": False, "role": ""}


@pytest.mark.asyncio
async def test_founder_note_requires_matching_native_registry_subject(boundary, monkeypatch):
    import secrets
    from command_tools._user_assertion import HEADER, SignedUser, sign_assertion
    from request_identity import AssertionMiddleware

    guard, provider, _, headers = boundary
    key = secrets.token_hex()
    monkeypatch.setenv("TANK_REQUIRE_ASSERTION", "true")
    monkeypatch.setenv("TANK_WORKSPACE_ASSERTION_KEY", key)

    async def claim(tenant, nonce, expires):
        return True

    monkeypatch.setattr("request_identity.claim_nonce", claim)

    def signed(role):
        note = sign_assertion("tank-workspace", SignedUser(TENANT, SUB, role), "GET", "/", b"", key=key)
        return {**headers, HEADER: note, "x-tervory-admin": SUB, "x-trigger-signin-token": provider.token()}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=AssertionMiddleware(guard)), base_url="http://offline") as client:
        assert (await client.get("/", headers=signed("founder"))).status_code == 403
        for record in registry._records.values():
            monkeypatch.setitem(record, "founders", [SUB])
        assert (await client.get("/", headers=signed("org:admin"))).status_code == 403
        assert (await client.get("/", headers=signed("founder"))).status_code == 200
        bearer = signed("founder")
        bearer["authorization"] = "Bearer " + bearer.pop("x-tank-key")
        assert (await client.get("/", headers=bearer)).status_code == 403


@pytest.mark.asyncio
async def test_native_provenance_retained_only_in_verified_request(boundary):
    from verified_oidc_context import current, VerifiedOIDCPrincipal
    app, provider, _, headers = boundary
    observed = []

    async def inspect(scope, receive, send):
        observed.append(current.get())
        await JSONResponse({})(scope, receive, send)

    app.app = inspect
    token = provider.token(**{oidc.ROLES_CLAIM: {'member': {ORG: 'fixture'}}})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://offline') as client:
        assert (await client.get('/', headers={**headers, 'x-trigger-signin-token': token})).status_code == 200
        assert current.get() is None
        assert (await client.get('/')).status_code == 200
    principal, unsigned = observed
    assert isinstance(principal, VerifiedOIDCPrincipal)
    assert (principal.issuer, principal.subject, principal.organisation_id, str(principal.tenant_id)) == (provider.issuer, SUB, ORG, TENANT)
    assert principal.upstream_audiences == (WEB_CLIENT,) and principal.member is True
    assert principal.credential_expires_at > __import__('time').time()
    assert unsigned is None and current.get() is None


@pytest.mark.asyncio
async def test_native_provenance_resets_after_handler_exception(boundary):
    from verified_oidc_context import current
    app, provider, _, headers = boundary

    async def fail(scope, receive, send):
        assert current.get() is not None
        raise RuntimeError('synthetic handler interruption')

    app.app = fail
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://offline') as client:
        with pytest.raises(RuntimeError, match='synthetic handler interruption'):
            await client.get('/', headers={**headers, 'x-trigger-signin-token': provider.token()})
    assert current.get() is None


@pytest.mark.asyncio
async def test_implicit_organisation_does_not_invent_private_provenance(boundary):
    from verified_oidc_context import current
    app, provider, _, headers = boundary
    observed = []

    async def inspect(scope, receive, send):
        observed.append(current.get())
        await JSONResponse({})(scope, receive, send)

    app.app = inspect
    token = provider.token(**{oidc.ORG_CLAIM: None, oidc.ROLES_CLAIM: {'member': {ORG: 'fixture'}}})
    supplied = {key: value for key, value in headers.items() if key != 'x-trigger-signin-org'}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://offline') as client:
        assert (await client.get('/', headers={**supplied, 'x-trigger-signin-token': token})).status_code == 200
    assert observed == [None] and current.get() is None
