"""Focused caller/approval contracts. No R2, provider, reconstruction or browser."""
import copy
from contextlib import asynccontextmanager
from dataclasses import replace
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException

if not os.environ.get('RIG_CAPTURE_SOURCE'):
    pytest.skip('Exact canonical private Rig source is required; never use the Tank mirror',allow_module_level=True)
RIG=Path(os.environ['RIG_CAPTURE_SOURCE']).resolve()
sys.path.insert(0,str(RIG/'agents/rig'))
from rigbox.three_d.capture_brain import BrainCaptureConsumer
from rigbox.three_d.assets import LocalAssets
from rig_capture_brain import PrivateBrainCapture, CaptureExecution, principal_digest
from verified_oidc_context import VerifiedOIDCPrincipal, current
import rig_capture_intake as intake


def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()


@pytest.fixture
async def candidate():
    tenant,capture=uuid4(),uuid4()
    principal=VerifiedOIDCPrincipal('https://issuer.invalid','synthetic-editor','studio-org',tenant,
                                    ('native-studio',),True,time.time()+600)
    photos=[]
    for slot in range(64):
        photos.append(dict(slot=slot,upload_id=str(uuid4()),revision=slot+1,
            sha256=hashlib.sha256(f'contract-photo-{slot}'.encode()).hexdigest(),size_bytes=100,
            width=1200,height=1200,warning='',ring=1 if slot<24 else 2 if slot<48 else 3,
            position=slot+1 if slot<24 else slot-23 if slot<48 else slot-47))
    manifest=dict(format='rig-capture-handoff/1',capture_id=str(capture),product_id='studio-light',source_revision=64,
                  dimensions_mm=[20,30,40],photos=photos,coverage_reviewed=True,quality_reviewed=True,
                  model_reconstructed=False,model_approved=False)
    calls=[]
    async def require(owner):
        if owner!=tenant:raise PermissionError('Other tenant')
    async def product(owner,name):
        assert owner==tenant and name=='studio-light'
    engine=SimpleNamespace(require=require,catalogue=SimpleNamespace(product=product),store=object(),assets=None,model_base='')
    consumer=object.__new__(BrainCaptureConsumer)
    consumer.enabled=True;consumer.engine=engine;consumer.forge=SimpleNamespace(capture_enabled=True)
    selection=dict(tenant_id=tenant,principal_sha256=principal_digest(principal),capture_id=capture,
        handoff_version=1,manifest_sha256=digest(manifest),image='registry/rig@sha256:'+'a'*64,
        anchors={'mount':dict(position_mm=[0,0,0],quaternion=[0,0,0,1])},cost_cap_usd='1',
        timeout_seconds=600,approval_id=uuid4(),expires_at=time.time()+500)
    adapter=PrivateBrainCapture(consumer,[selection],enabled=True)
    parsed=CaptureExecution.model_validate(selection)
    proposal,_,_=await consumer.plan(tenant,capture,1,digest(manifest),manifest,**parsed.execution())
    from rigbox.three_d.forge import wire_job
    from rig_forge_routes import Reserve
    from paid_steps import fingerprint
    wire=wire_job(proposal)
    reserve=Reserve.model_validate({k:wire[k] for k in ('tenant_id','job_id','home_region','method','timeout_seconds','cost_cap_usd')})
    grant=dict(tenant_id=str(tenant),job_id=str(proposal.id),method='photogrammetry',image=selection['image'],
               timeout_seconds=600,paid_step_approval_id=str(selection['approval_id']))
    row=dict(request=reserve.model_dump(mode='json'),grant_payload=grant,reserved_usd=Decimal('.01'),
        image=selection['image'],max_seconds=600,max_job_usd=Decimal('1'),approval_state='approved',
        request_hash=fingerprint(reserve.model_dump()))
    class Conn:
        async def fetchrow(self,sql,*args):
            calls.append((sql,args))
            if 'JOIN tank.rig_forge_limits' in sql:
                assert args==(tenant,proposal.id,selection['approval_id'])
                return self.row
            if 'FROM tank.rig_capture_sets' in sql:
                assert args==(tenant,capture);return {'id':capture}
            if 'FROM tank.rig_capture_handoffs' in sql:
                assert args==(tenant,capture,1);return {'sha256':digest(manifest),'manifest':manifest}
            raise AssertionError('No photo/storage/job query expected')
        @asynccontextmanager
        async def transaction(self,**kwargs):yield self
        @asynccontextmanager
        async def acquire(self,**kwargs):yield self
    conn=Conn();conn.row=row
    token=current.set(principal)
    yield SimpleNamespace(tenant=tenant,capture=capture,manifest=manifest,principal=principal,adapter=adapter,
        consumer=consumer,engine=engine,selection=selection,proposal=proposal,row=row,conn=conn,calls=calls)
    current.reset(token);intake.disable_private_capture()


@pytest.mark.asyncio
async def test_exact_existing_admission_is_read_only_and_default_off(candidate):
    c=candidate
    disabled=PrivateBrainCapture(c.consumer,[c.selection])
    with pytest.raises(HTTPException) as error:await disabled.admit(c.principal,c.capture,1,digest(c.manifest),c.manifest,c.conn)
    assert error.value.status_code==503 and not c.calls
    approved=await c.adapter.admit(c.principal,c.capture,1,digest(c.manifest),c.manifest,c.conn)
    assert approved.approval_id==c.selection['approval_id']
    assert len(c.calls)==1 and c.calls[0][0].lstrip().startswith('SELECT')
    assert 'a.tenant_id=f.tenant_id' in c.calls[0][0] and 'WHERE f.tenant_id=$1' in c.calls[0][0]
    # A mutated caller dictionary cannot change the frozen configuration snapshot.
    c.selection['anchors']['mount']['position_mm'][0]=99
    assert (await c.adapter.admit(c.principal,c.capture,1,digest(c.manifest),c.manifest,c.conn)).anchors['mount']['position_mm']==[0,0,0]


@pytest.mark.asyncio
@pytest.mark.parametrize('change',['issuer','subject','tenant','audience','org','expiry','member','version','digest','selection-expiry'])
async def test_principal_and_exact_handoff_denial_precedes_reservation_read(candidate,change):
    c=candidate;principal=c.principal;version=1;sha=digest(c.manifest)
    changes={'issuer':{'issuer':'https://other.invalid'},'subject':{'subject':'other-editor'},
        'tenant':{'tenant_id':uuid4()},'audience':{'upstream_audiences':('other-aud',)},
        'org':{'organisation_id':'other-org'},'expiry':{'credential_expires_at':time.time()-1},'member':{'member':False}}
    if change in changes:principal=replace(principal,**changes[change])
    elif change=='version':version=2
    elif change=='digest':sha='0'*64
    else:c.adapter=PrivateBrainCapture(c.consumer,[{**c.selection,'expires_at':time.time()-1}],enabled=True)
    token=current.set(principal)
    try:
        with pytest.raises(HTTPException) as error:await c.adapter.admit(principal,c.capture,version,sha,c.manifest,c.conn)
        assert error.value.status_code==403 and not c.calls
    finally:current.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize('change',['missing','revoked','pending','request','hash','image','budget','timeout','grant-tenant','grant-image','grant-approval'])
async def test_changed_authority_never_calls_bridge(candidate,change):
    c=candidate
    if change=='missing':c.conn.row=None
    elif change in {'revoked','pending'}:c.row['approval_state']='denied' if change=='revoked' else 'pending'
    elif change=='request':c.row['request']={**c.row['request'],'cost_cap_usd':'2'}
    elif change=='hash':c.row['request_hash']='0'*64
    elif change=='image':c.row['image']='registry/other@sha256:'+'b'*64
    elif change=='budget':c.row['max_job_usd']=Decimal('.5')
    elif change=='timeout':c.row['max_seconds']=60
    else:
        key={'grant-tenant':'tenant_id','grant-image':'image','grant-approval':'paid_step_approval_id'}[change]
        c.row['grant_payload'][key]=str(uuid4())
    with pytest.raises(HTTPException) as error:await c.adapter.admit(c.principal,c.capture,1,digest(c.manifest),c.manifest,c.conn)
    assert error.value.status_code==403
    assert all(sql.lstrip().startswith('SELECT') for sql,_ in c.calls)


@pytest.mark.asyncio
async def test_existing_private_prepare_route_passes_only_server_selection(candidate,monkeypatch,tmp_path):
    c=candidate
    import request_identity,rig_rooms
    monkeypatch.setattr(request_identity,'enabled',lambda:True);monkeypatch.setattr(rig_rooms,'rooms_on',lambda:False)
    c.engine.assets=LocalAssets(tmp_path)
    async def require_key(request,key):
        if key!='contract-only-key':raise HTTPException(401)
    tank=SimpleNamespace(RIG_AGENT_URL='http://127.0.0.1:8041',require_key=require_key)
    intake.bind_private_capture(c.engine,tank.RIG_AGENT_URL,pool=c.conn,brain=c.adapter)
    passed=[]
    async def boundary(tenant,capture,version,sha,manifest,reader,**execution):
        # Stop at the real consumer invocation boundary: no reconstruction,
        # staging, model output or job database mutation is substituted.
        passed.append((tenant,capture,version,sha,execution))
        raise HTTPException(503,'Contract check stopped before Forge staging.')
    monkeypatch.setattr(c.consumer,'prepare',boundary)
    app=FastAPI();app.include_router(intake.build_router(tank))
    role={'value':'org:admin'}
    @app.middleware('http')
    async def labelled_authority(request,call_next):
        user=SimpleNamespace(tenant_id=str(c.tenant),user_id=c.principal.subject,role=role['value'])
        request.state.tank_signed_actor=user
        accepted=request_identity.accepted.set(user);native=current.set(c.principal)
        try:return await call_next(request)
        finally:current.reset(native);request_identity.accepted.reset(accepted)
    path=f'/v1/rig/3d/private-captures/{c.capture}/handoff/1/prepare'
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app,client=('127.0.0.1',1)),base_url='http://private') as client:
        headers={'x-tank-key':'contract-only-key','x-tervory-user':c.principal.subject}
        body={'sha256':digest(c.manifest)}
        assert (await client.post(path,json=body,headers=headers)).status_code==503
        assert passed[0][:4]==(c.tenant,c.capture,1,digest(c.manifest))
        assert passed[0][4]['image']==c.selection['image']
        assert passed[0][4]['approval_id']==c.selection['approval_id']
        passed.clear()
        c.row['approval_state']='denied'
        response=await client.post(path,json=body,headers=headers)
        assert response.status_code==403 and 'handoff is preserved' in response.text
        assert passed==[]
        c.row['approval_state']='approved'
        for extra in ({'tenant_id':str(uuid4())},{'image':'browser-picked'},{'approval_id':str(uuid4())}):
            assert (await client.post(path,json={**body,**extra},headers=headers)).status_code==422
        role['value']='member'
        assert (await client.post(path,json=body,headers=headers)).status_code==403
        assert passed==[]
    intake.disable_private_capture()
    assert intake.build_router(tank).routes==[]


def test_genuine_cpu_forge_packaging_includes_boto3_not_a_test_substitute():
    root=RIG/'agents/rig/forge'
    locked=(root/'requirements.lock').read_text()
    assert 'boto3==1.40.47 --hash=sha256:33b291200cbb042ca8faac0b52a5d460850712641930d32335b75bc65e88653c' in locked
    assert 'botocore==1.40.76 --hash=sha256:fe425d386e48ac64c81cbb4a7181688d813df2e2b4c78b95ebe833c9e868c6f4' in locked
    for dependency in ('s3transfer==','jmespath==','python-dateutil==','urllib3=='):assert dependency in locked
    assert 'boto3==1.40.47' in (root/'requirements.in').read_text()
    runtime=(root/'Dockerfile').read_text().split('FROM runtime AS test')[0]
    assert '--require-hashes -r requirements.lock' in runtime
    assert 'COPY . /app/forge/' in runtime
    assert 'import boto3' in (root/'storage.py').read_text()


def test_bridge_imports_with_normal_rig_and_chassis_paths_only():
    import subprocess
    chassis=Path(__file__).resolve().parents[1]/'agents/_chassis'
    code='import sys; sys.path[:0]='+repr([str(RIG/'agents/rig'),str(chassis)])+'; from rigbox.three_d.capture_brain import BrainCaptureConsumer; from rig_brain.forge import Approval'
    result=subprocess.run([sys.executable,'-I','-c',code],capture_output=True,text=True,timeout=15)
    assert result.returncode==0,result.stderr
    for name in ('agents/rig/Dockerfile','agents/rig/Dockerfile.brain'):
        assert 'capture_binding.py /app/forge/capture_binding.py' in (RIG/name).read_text()
