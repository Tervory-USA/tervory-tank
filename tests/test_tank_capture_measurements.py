"""Changed measurement/handoff/status contracts only; no reconstruction or storage."""
import copy
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI,HTTPException

pytest_plugins = ('test_tank_capture_brain_caller',)

from test_tank_capture_brain_caller import digest
from rigbox.three_d.capture_consumer import CaptureMeasurements, Handoff
from verified_oidc_context import current
import rig_capture_intake as intake


def measurements():
    return {'units':'mm','coordinate_frame':'Origin at measured base centre; +X right, +Y up, +Z front',
            'anchors':{'mount':{'position_mm':[0,0,0],'quaternion':[0,0,0,1]}},'reviewed':True}


@pytest.mark.parametrize('change',[{'units':'cm'},{'reviewed':False},{'reviewed':1},{'anchors':{}},{'coordinate_frame':' '},
    {'anchors':{'mount':{'position_mm':[0,0,0],'quaternion':[0,0,0,0]}}}])
def test_invalid_or_unreviewed_measurements_are_refused(change):
    with pytest.raises(ValueError):CaptureMeasurements.model_validate({**measurements(),**change})


@pytest.mark.asyncio
async def test_versioned_units_and_reviewed_anchor_binding(candidate):
    c=candidate
    legacy=copy.deepcopy(c.manifest)
    assert Handoff.model_validate(legacy).measurements is None
    measured={**legacy,'format':'rig-capture-handoff/2','measurements':measurements()}
    Handoff.model_validate(measured)
    with pytest.raises(ValueError):Handoff.model_validate({**measured,'format':'rig-capture-handoff/1'})
    with pytest.raises(ValueError):Handoff.model_validate({**legacy,'format':'rig-capture-handoff/2'})
    args={k:c.selection[k] for k in ('anchors','image','cost_cap_usd','timeout_seconds','approval_id')}
    planned=await c.consumer.plan(c.tenant,c.capture,2,digest(measured),measured,**args)
    assert planned[0].anchors['mount'].position_mm==(0,0,0)
    wrong=copy.deepcopy(args);wrong['anchors']['mount']['position_mm']=[1,0,0]
    with pytest.raises(ValueError,match='reviewed immutable'):await c.consumer.plan(c.tenant,c.capture,2,digest(measured),measured,**wrong)
    changed=copy.deepcopy(measured);changed['measurements']['coordinate_frame']='Different measured origin and axes'
    changed_job=await c.consumer.plan(c.tenant,c.capture,3,digest(changed),changed,**args)
    assert changed_job[0].id!=planned[0].id
    assert c.calls==[] # Planning cannot reserve or execute a job.


@pytest.mark.asyncio
async def test_read_only_admission_states_do_not_expose_authority(candidate):
    c=candidate
    async def status():return await c.adapter.status(c.principal,c.capture,1,digest(c.manifest),c.manifest,c.conn)
    c.adapter.enabled=False;assert (await status())['state']=='not_enabled'
    c.adapter.enabled=True
    saved=c.adapter._selections;c.adapter._selections=();assert (await status())['state']=='pending'
    c.adapter._selections=saved
    c.row['approval_state']='pending';assert (await status())['state']=='pending'
    c.row['approval_state']='denied';assert (await status())['state']=='denied'
    c.row['approval_state']='approved';ready=await status()
    assert ready['state']=='ready' and set(ready)=={'state','message'}
    assert c.selection['image'] not in json.dumps(ready) and str(c.selection['approval_id']) not in json.dumps(ready)
    assert all(sql.lstrip().startswith('SELECT') for sql,_ in c.calls)


@pytest.mark.asyncio
async def test_existing_handoff_route_saves_immutable_measurements_and_legacy(candidate,monkeypatch,tmp_path):
    c=candidate
    import request_identity,rig_rooms
    from rigbox.three_d.assets import LocalAssets
    monkeypatch.setattr(request_identity,'enabled',lambda:True);monkeypatch.setattr(rig_rooms,'rooms_on',lambda:False)
    c.engine.assets=LocalAssets(tmp_path)
    records={}
    async def fetchrow(sql,*args):
        assert args[0]==c.tenant and args[1]==c.capture
        if 'FROM tank.rig_capture_sets' in sql:return {'id':c.capture,'product_id':'studio-light','revision':64}
        if 'sha256=$3' in sql:
            return next(({'version':v} for v,r in records.items() if r['sha256']==args[2]),None)
        if 'version=$3' in sql:return records.get(args[2])
        raise AssertionError('Unexpected query')
    async def fetch(sql,*args):
        assert args==(c.tenant,c.capture)
        return [{k:v for k,v in p.items() if k not in {'ring','position'}} for p in c.manifest['photos']]
    async def fetchval(sql,*args):return max(records,default=0)+1
    async def execute(sql,*args):
        assert sql.startswith('INSERT INTO tank.rig_capture_handoffs')
        assert args[:2]==(c.tenant,c.capture)
        records[args[2]]={'sha256':args[4],'manifest':json.loads(args[5])}
    c.conn.fetchrow=fetchrow;c.conn.fetch=fetch;c.conn.fetchval=fetchval;c.conn.execute=execute
    async def require_key(request,key):
        if key!='contract-only-key':raise HTTPException(401)
    tank=SimpleNamespace(RIG_AGENT_URL='http://127.0.0.1:8041',require_key=require_key)
    intake.bind_private_capture(c.engine,tank.RIG_AGENT_URL,pool=c.conn)
    app=FastAPI();app.include_router(intake.build_router(tank))
    @app.middleware('http')
    async def labelled_identity(request,call_next):
        user=SimpleNamespace(tenant_id=str(c.tenant),user_id=c.principal.subject,role='org:admin')
        request.state.tank_signed_actor=user
        signed=request_identity.accepted.set(user);native=current.set(c.principal)
        try:return await call_next(request)
        finally:current.reset(native);request_identity.accepted.reset(signed)
    path=f'/v1/rig/3d/private-captures/{c.capture}/handoff'
    headers={'x-tank-key':'contract-only-key','x-tervory-user':c.principal.subject}
    body={'revision':64,'dimensions_mm':[20,30,40],'coverage_reviewed':True,'quality_reviewed':True}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app,client=('127.0.0.1',1)),base_url='http://private') as client:
        legacy=(await client.post(path,json=body,headers=headers)).json()
        assert legacy['manifest']['format']=='rig-capture-handoff/1' and 'measurements' not in legacy['manifest']
        measured=(await client.post(path,json={**body,'measurements':measurements()},headers=headers)).json()
        assert measured['version']==2 and measured['sha256']==digest(measured['manifest'])
        assert measured['manifest']['measurements']==measurements()
        assert measured['manifest']['model_approved'] is False and measured['manifest']['model_reconstructed'] is False
        retry=(await client.post(path,json={**body,'measurements':measurements()},headers=headers)).json()
        assert retry==measured and len(records)==2
        altered=measurements();altered['anchors']['mount']['position_mm']=[1,0,0]
        third=(await client.post(path,json={**body,'measurements':altered},headers=headers)).json()
        assert third['version']==3 and third['sha256']!=measured['sha256']
        saved=(await client.get(path+'/2',headers=headers)).json()
        assert saved['manifest']==measured['manifest'] and saved['admission']['state']=='not_enabled'
        denied=await client.post(path,json={**body,'measurements':{**measurements(),'reviewed':False}},headers=headers)
        assert denied.status_code==422 and len(records)==3
    intake.disable_private_capture()


@pytest.mark.asyncio
async def test_local_consumer_cannot_silently_drop_new_reviewed_measurements(candidate):
    c=candidate
    import hashlib
    from rigbox.three_d.capture_consumer import CaptureConsumer
    manifest=copy.deepcopy(c.manifest);data={}
    for photo in manifest['photos']:
        raw=(b'\x89PNG\r\n\x1a\n'+str(photo['slot']).encode()).ljust(100,b' ')
        photo['sha256']=hashlib.sha256(raw).hexdigest();data[photo['upload_id']]=raw
    manifest.update(format='rig-capture-handoff/2',measurements=measurements())
    consumer=object.__new__(CaptureConsumer);consumer.engine=c.engine
    async def previous(*args):return None
    consumer.engine.store=SimpleNamespace(job=previous)
    class StopBeforeStaging(Exception):pass
    async def stage(job,photos):
        assert job.anchors['mount'].position_mm==(0,0,0)
        assert job.anchors['mount'].quaternion==(0,0,0,1)
        assert job.capture_provenance.manifest_sha256==digest(manifest)
        raise StopBeforeStaging()
    consumer.backend=SimpleNamespace(evidence_kind='deterministic-fixture',stage=stage)
    async def read(tenant,capture,photo):return data[str(photo.upload_id)]
    with pytest.raises(StopBeforeStaging):
        await consumer.prepare(c.tenant,c.capture,2,digest(manifest),manifest,read)
