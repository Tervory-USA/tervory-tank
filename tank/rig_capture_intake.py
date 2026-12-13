"""Default-off private capture intake. Durable photos and handoffs; optional explicit local-only consumer."""
import asyncio
from dataclasses import dataclass
import hashlib
from io import BytesIO
from ipaddress import ip_address
import json
import math
import re
import time
from urllib.parse import urlsplit
from uuid import UUID
import warnings
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse

LIMIT=20_000_000
HEADERS={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'}
_binding=None

@dataclass(frozen=True)
class Binding:
    engine: object
    pool: object
    origin: str
    consumer: object = None
    brain: object = None

def bind_private_capture(engine,origin,*,pool,backend=None,brain=None):
    global _binding
    _binding=None
    from rigbox.three_d.assets import LocalAssets
    value=urlsplit(origin)
    if (value.scheme!='http' or not value.hostname or not ip_address(value.hostname).is_loopback or not value.port
        or value.username or value.password or value.path or value.query or value.fragment
        or not isinstance(engine.assets,LocalAssets) or engine.model_base):raise ValueError('Private LocalAssets required')
    consumer=None
    if backend is not None:
        from rigbox.three_d.capture_consumer import CaptureConsumer
        consumer=CaptureConsumer(engine,backend)
    if brain is not None:
        from rig_capture_brain import PrivateBrainCapture
        if (backend is not None or not isinstance(brain,PrivateBrainCapture)
            or brain.consumer.engine.store is not engine.store
            or brain.consumer.engine.catalogue is not engine.catalogue
            or brain.consumer.engine.assets is not engine.assets):
            raise ValueError('One private capture adapter bound to this engine is required')
    _binding=Binding(engine,pool,origin,consumer,brain)

def disable_private_capture():
    global _binding
    _binding=None

def inspect_photo(data):
    from PIL import Image, ImageStat, ImageFilter
    with warnings.catch_warnings():
        warnings.simplefilter('error',Image.DecompressionBombWarning)
        with Image.open(BytesIO(data)) as im:
            if im.format not in {'JPEG','PNG'} or max(im.size)>3000 or min(im.size)<1:raise ValueError()
            media='image/jpeg' if im.format=='JPEG' else 'image/png'
            im.verify()
        with Image.open(BytesIO(data)) as im:
            im.load();width,height=im.size
            probe=im.convert('L').resize((128,128))
            light=ImageStat.Stat(probe).mean[0]
            edge=ImageStat.Stat(probe.filter(ImageFilter.FIND_EDGES)).var[0]
            warning=('Small image: check the original resolution.' if min(width,height)<1200 else
                     'Dark image: check lighting.' if light<45 else 'Bright image: check exposure.' if light>235 else
                     'Low detail: check focus.' if edge<25 else '')
    return width,height,warning,media

def build_router(tank):
    binding=_binding;router=APIRouter()
    if binding is None:return router
    pool=binding.pool
    async def actor(request):
        import request_identity
        from verified_oidc_context import verified_principal
        from rig_rooms import rooms_on
        if (_binding is not binding or tank.RIG_AGENT_URL!=binding.origin or not request_identity.enabled() or rooms_on()):raise HTTPException(404,'Private capture unavailable.')
        try:local=request.client is not None and ip_address(request.client.host).is_loopback
        except ValueError:local=False
        if not local:raise HTTPException(403,'Private capture unavailable.')
        key=await tank.require_key(request,request.headers.get('x-tank-key',''))
        user=getattr(request.state,'tank_signed_actor',None)
        if (key is not None or user is None or request_identity.accepted.get() is not user or user.role!='org:admin'
            or request.headers.get('x-tervory-user')!=user.user_id):raise HTTPException(403,'Private capture unavailable.')
        try:
            principal=verified_principal(user.tenant_id,user.user_id,time.time())
            await binding.engine.require(principal.tenant_id)
        except Exception:raise HTTPException(403,'Private capture unavailable.') from None
        return principal.tenant_id
    async def body(request):
        raw=await request.body()
        if len(raw)>2048:raise ValueError()
        value=json.loads(raw)
        if not isinstance(value,dict):raise ValueError()
        return value
    async def photos(tenant,capture,conn=None):
        return await (conn or pool).fetch('''SELECT DISTINCT ON(slot) slot,upload_id,revision,sha256,
          octet_length(data) AS size_bytes,width,height,warning FROM tank.rig_capture_photos
          WHERE tenant_id=$1 AND capture_id=$2 ORDER BY slot,revision DESC''',tenant,capture)
    async def read(tenant,capture):
        # One snapshot: no mixed row/photo revisions during a concurrent write.
        async with pool.acquire() as conn, conn.transaction(isolation='repeatable_read',readonly=True):
            row=await conn.fetchrow('SELECT * FROM tank.rig_capture_sets WHERE tenant_id=$1 AND id=$2',tenant,capture)
            if row is None:raise ValueError()
            latest=await conn.fetchrow('SELECT version,source_revision,sha256 FROM tank.rig_capture_handoffs WHERE tenant_id=$1 AND capture_id=$2 ORDER BY version DESC LIMIT 1',tenant,capture)
            items=[dict(p) for p in await photos(tenant,capture,conn)]
            for item in items:item['upload_id']=str(item['upload_id'])
            preparation=None
            if binding.consumer is not None:
                preparation={'evidence_kind':binding.consumer.backend.evidence_kind,'job':None}
                if latest:
                    job_id=binding.consumer.job_id(tenant,capture,latest['version'],latest['sha256'])
                    job=await binding.engine.store.job(tenant,job_id)
                    if job:preparation['job']=binding.engine.job_view(job)
            return {'id':str(capture),'product_id':row['product_id'],'revision':row['revision'],'photos':items,'handoff':dict(latest) if latest else None,'preparation':preparation}
    def failure(status=422,message='Capture could not be saved. Check the photo and try again.'):
        return JSONResponse({'error':message},status_code=status,headers=HEADERS)
    @router.get('/v1/rig/3d/private-captures')
    async def listing(request:Request):
        try:
            tenant=await actor(request)
            rows=await pool.fetch('SELECT id,product_id,revision FROM tank.rig_capture_sets WHERE tenant_id=$1 ORDER BY created_at DESC,id DESC LIMIT 100',tenant)
            return JSONResponse({'sets':[{**dict(r),'id':str(r['id'])} for r in rows]},headers=HEADERS)
        except Exception:return failure(403,'Private capture unavailable.')
    @router.post('/v1/rig/3d/private-captures/{capture}')
    async def create(capture:UUID,request:Request):
        try:
            tenant=await actor(request);value=await body(request)
            if set(value)!={'product_id'} or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,40}',value['product_id']):raise ValueError()
            if not await binding.engine.catalogue.store.product_exists(str(tenant),value['product_id']):raise ValueError()
            await pool.execute('INSERT INTO tank.rig_capture_sets(tenant_id,id,product_id) VALUES($1,$2,$3) ON CONFLICT DO NOTHING',tenant,capture,value['product_id'])
            result=await read(tenant,capture)
            if result['product_id']!=value['product_id']:return failure(409,'Capture identity changed. Start a new capture set.')
            return JSONResponse(result,headers=HEADERS)
        except Exception:return failure(403,'Capture unavailable. Check the product and organisation.')
    @router.get('/v1/rig/3d/private-captures/{capture}')
    async def get(capture:UUID,request:Request):
        try:return JSONResponse(await read(await actor(request),capture),headers=HEADERS)
        except Exception:return failure(403,'Capture unavailable.')
    @router.post('/v1/rig/3d/private-captures/{capture}/photos/{slot}/{upload}')
    async def upload(capture:UUID,slot:int,upload:UUID,request:Request):
        try:
            tenant=await actor(request)
            expected=int(request.headers.get('x-capture-revision','-1'))
            claimed=request.headers.get('x-capture-sha256','')
            if not 0<=slot<64 or expected<0 or not re.fullmatch('[0-9a-f]{64}',claimed):raise ValueError()
            data=bytearray()
            async for chunk in request.stream():
                data.extend(chunk)
                if len(data)>LIMIT:return failure(413,'Photos must be at most 20 MB.')
            data=bytes(data)
            if not data or hashlib.sha256(data).hexdigest()!=claimed:raise ValueError()
            width,height,warning,media=await asyncio.to_thread(inspect_photo,data)
            async with pool.acquire() as conn, conn.transaction():
                row=await conn.fetchrow('SELECT revision FROM tank.rig_capture_sets WHERE tenant_id=$1 AND id=$2 FOR UPDATE',tenant,capture)
                if row is None:raise ValueError()
                prior=await conn.fetchrow('SELECT sha256,slot FROM tank.rig_capture_photos WHERE tenant_id=$1 AND capture_id=$2 AND upload_id=$3',tenant,capture,upload)
                if prior:
                    if prior['sha256']!=claimed or prior['slot']!=slot:return failure(409,'Upload identity already used. Reload the capture set.')
                else:
                    if row['revision']!=expected:return failure(409,'Capture changed in another tab. Reload before uploading this photo.')
                    usage=await conn.fetchrow('SELECT count(*) AS count,coalesce(sum(octet_length(data)),0) AS bytes FROM tank.rig_capture_photos WHERE tenant_id=$1 AND capture_id=$2',tenant,capture)
                    if usage['count']>=256 or usage['bytes']+len(data)>1_000_000_000:return failure(413,'This capture set reached its storage limit. Start a new set.')
                    await conn.execute('INSERT INTO tank.rig_capture_photos VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)',tenant,capture,upload,slot,expected+1,claimed,data,width,height,warning,media)
                    await conn.execute('UPDATE tank.rig_capture_sets SET revision=revision+1 WHERE tenant_id=$1 AND id=$2',tenant,capture)
            return JSONResponse(await read(tenant,capture),headers=HEADERS)
        except HTTPException:return failure(403,'Private capture unavailable.')
        except Exception:return failure()
    @router.get('/v1/rig/3d/private-captures/{capture}/photos/{upload}')
    async def preview(capture:UUID,upload:UUID,request:Request):
        try:
            tenant=await actor(request)
            row=await pool.fetchrow('SELECT data,media,sha256 FROM tank.rig_capture_photos WHERE tenant_id=$1 AND capture_id=$2 AND upload_id=$3',tenant,capture,upload)
            if not row or hashlib.sha256(row['data']).hexdigest()!=row['sha256']:raise ValueError()
            return Response(row['data'],media_type=row['media'],headers=HEADERS)
        except Exception:return failure(403,'Photo unavailable.')
    @router.post('/v1/rig/3d/private-captures/{capture}/handoff')
    async def handoff(capture:UUID,request:Request):
        try:
            tenant=await actor(request);value=await body(request)
            fields={'revision','dimensions_mm','coverage_reviewed','quality_reviewed'}
            if set(value) not in (fields,fields|{'measurements'}) or value['coverage_reviewed'] is not True or value['quality_reviewed'] is not True:raise ValueError()
            measurements=None
            if 'measurements' in value:
                from rigbox.three_d.capture_consumer import CaptureMeasurements
                measurements=CaptureMeasurements.model_validate(value['measurements']).model_dump(mode='json')
            dimensions=value['dimensions_mm']
            if not isinstance(dimensions,list) or len(dimensions)!=3 or any(type(n) not in (int,float) or not math.isfinite(n) or not .01<=n<=100000 for n in dimensions):raise ValueError()
            async with pool.acquire() as conn, conn.transaction():
                row=await conn.fetchrow('SELECT * FROM tank.rig_capture_sets WHERE tenant_id=$1 AND id=$2 FOR UPDATE',tenant,capture)
                if not row:raise ValueError()
                if type(value['revision']) is not int or value['revision']!=row['revision']:return failure(409,'Capture changed. Reload and review its coverage again.')
                items=[dict(p) for p in await photos(tenant,capture,conn)]
                if len(items)!=64 or len({p['sha256'] for p in items})!=64:return failure(422,'Review all 64 distinct photos across the three rings before saving a handoff.')
                for p in items:
                    p['upload_id']=str(p['upload_id']);p['ring']=1 if p['slot']<24 else 2 if p['slot']<48 else 3
                    p['position']=p['slot']+1 if p['slot']<24 else p['slot']-23 if p['slot']<48 else p['slot']-47
                manifest={'format':'rig-capture-handoff/1','capture_id':str(capture),'product_id':row['product_id'],'source_revision':row['revision'],
                          'dimensions_mm':dimensions,'photos':items,'coverage_reviewed':True,'quality_reviewed':True,'model_reconstructed':False,'model_approved':False}
                if measurements is not None:
                    manifest.update(format='rig-capture-handoff/2',measurements=measurements)
                raw=json.dumps(manifest,sort_keys=True,separators=(',',':'));sha=hashlib.sha256(raw.encode()).hexdigest()
                old=await conn.fetchrow('SELECT version FROM tank.rig_capture_handoffs WHERE tenant_id=$1 AND capture_id=$2 AND sha256=$3',tenant,capture,sha)
                version=old['version'] if old else await conn.fetchval('SELECT coalesce(max(version),0)+1 FROM tank.rig_capture_handoffs WHERE tenant_id=$1 AND capture_id=$2',tenant,capture)
                if not old:await conn.execute('INSERT INTO tank.rig_capture_handoffs VALUES($1,$2,$3,$4,$5,$6::jsonb)',tenant,capture,version,row['revision'],sha,raw)
            return JSONResponse({'version':version,'sha256':sha,'manifest':manifest},headers=HEADERS)
        except HTTPException:return failure(403,'Private capture unavailable.')
        except Exception:return failure(422,'Review the capture coverage and measurements before saving.')
    @router.get('/v1/rig/3d/private-captures/{capture}/handoff/{version}')
    async def saved_handoff(capture:UUID,version:int,request:Request):
        try:
            tenant=await actor(request)
            row=await pool.fetchrow('SELECT sha256,manifest FROM tank.rig_capture_handoffs WHERE tenant_id=$1 AND capture_id=$2 AND version=$3',tenant,capture,version)
            if row is None:raise ValueError()
            manifest=json.loads(row['manifest']) if isinstance(row['manifest'],str) else row['manifest']
            admission={'state':'not_enabled','message':'Forge preparation is not enabled. The saved handoff is preserved.'}
            if binding.brain is not None:
                from verified_oidc_context import current
                admission=await binding.brain.status(current.get(),capture,version,row['sha256'],manifest,pool)
                if await actor(request)!=tenant:raise HTTPException(403,'Capture access changed.')
            return JSONResponse({'version':version,'sha256':row['sha256'],'manifest':manifest,'admission':admission},headers=HEADERS)
        except Exception:return failure(403,'Handoff unavailable.')
    @router.post('/v1/rig/3d/private-captures/{capture}/handoff/{version}/prepare')
    async def prepare_handoff(capture:UUID,version:int,request:Request):
        try:
            tenant=await actor(request)
            if binding.consumer is None and binding.brain is None:return failure(409,'Private preparation is unavailable. Your saved handoff is preserved.')
            value=await body(request)
            if set(value)!={'sha256'} or not isinstance(value['sha256'],str) or not re.fullmatch('[a-f0-9]{64}',value['sha256']) or version<1:raise ValueError()
            # Serialize retries across workers, not only within this process. The
            # stable forge job ID also covers a lost response or process restart.
            async with pool.acquire() as conn, conn.transaction():
                row=await conn.fetchrow('SELECT id FROM tank.rig_capture_sets WHERE tenant_id=$1 AND id=$2 FOR UPDATE',tenant,capture)
                if row is None:return failure(403,'Handoff unavailable.')
                saved=await conn.fetchrow('SELECT sha256,manifest FROM tank.rig_capture_handoffs WHERE tenant_id=$1 AND capture_id=$2 AND version=$3',tenant,capture,version)
                if saved is None:return failure(403,'Handoff unavailable.')
                if saved['sha256']!=value['sha256']:return failure(409,'The saved handoff checksum changed. Reopen that exact version.')
                manifest=json.loads(saved['manifest']) if isinstance(saved['manifest'],str) else saved['manifest']
                selection=None
                principal=None
                if binding.brain is not None:
                    from verified_oidc_context import current
                    principal=current.get()
                    selection=await binding.brain.admit(principal,capture,version,saved['sha256'],manifest,conn)
                    # Existing route authentication is checked after awaited admission.
                    if await actor(request)!=tenant or current.get() is not principal:raise HTTPException(403,'Capture access changed.')
                async def read_photo(owner,capture_id,photo):
                    if binding.brain is not None:
                        from verified_oidc_context import current
                        if await actor(request)!=tenant or current.get() is not principal:raise HTTPException(403,'Capture access changed.')
                        # Recheck current approval at the start/end of each bounded
                        # read pass. Brain independently checks again before submission.
                        if photo.slot in {0,63}:
                            fresh=await binding.brain.admit(principal,capture,version,saved['sha256'],manifest,conn)
                            if fresh!=selection:raise HTTPException(403,'Capture execution changed.')
                    if owner!=tenant or capture_id!=capture:raise ValueError()
                    item=await conn.fetchrow('SELECT * FROM tank.rig_capture_photos WHERE tenant_id=$1 AND capture_id=$2 AND upload_id=$3',owner,capture_id,photo.upload_id)
                    if item is None or any(item[k]!=getattr(photo,k) for k in ('slot','revision','sha256','width','height','warning')):raise ValueError()
                    data=bytes(item['data'])
                    if len(data)!=photo.size_bytes or hashlib.sha256(data).hexdigest()!=photo.sha256:raise ValueError()
                    width,height,warning,media=await asyncio.to_thread(inspect_photo,data)
                    if (width,height,warning,media)!=(photo.width,photo.height,photo.warning,item['media']):raise ValueError()
                    return data
                if binding.brain is not None:
                    result=await binding.brain.consumer.prepare(tenant,capture,version,saved['sha256'],manifest,
                                                                read_photo,**selection.execution())
                else:
                    result=await binding.consumer.prepare(tenant,capture,version,saved['sha256'],manifest,read_photo)
            return JSONResponse(result,headers=HEADERS)
        except HTTPException as exc:
            return failure(exc.status_code if exc.status_code in {403,409,503} else 403,
                           exc.detail if isinstance(exc.detail,str) else 'Private preparation unavailable.')
        except Exception:return failure(422,'Preparation could not be confirmed. Check saved progress and retry this same handoff; it will not create a second model. Invalid photos require a reviewed new handoff.')
    return router
