"use client";
import {useEffect,useRef,useState} from 'react';
import {prepare,RINGS,where} from './capture';
import {MeasurementFields} from './measurement-fields';
import {emptyMeasurements,measurementDraft,reviewedMeasurements} from './measurements';
type Admission={state:'not_enabled'|'pending'|'denied'|'ready';message:string};
type Photo={slot:number;upload_id:string;sha256:string;size_bytes:number;width:number;height:number;warning:string};
type SetRow={id:string;product_id:string;revision:number};
type Preparation={evidence_kind:"deterministic-fixture"|"local-cpu";job:null|{id:string;status:string;report?:{sha256:string}}};
type Capture=SetRow&{preparation?:Preparation|null;photos:Photo[];handoff:null|{version:number;source_revision:number;sha256:string}};
type Pending={blob:Blob;slot:number;id:string;sha:string;revision:number};
const base='/rig/admin/three-d/capture/private/';
export function ResumableCapture({initialSets,initialId}:{initialSets:SetRow[];initialId?:string}){
 const [ready,setReady]=useState(false),[reviewDirty,setReviewDirty]=useState(false);
 const [sets,setSets]=useState(initialSets),[capture,setCapture]=useState<Capture|null>(null),[product,setProduct]=useState(''),[busy,setBusy]=useState(false),[status,setStatus]=useState(''),[attempt,setAttempt]=useState<Pending|null>(null),[retake,setRetake]=useState<number|null>(null),[coverage,setCoverage]=useState(false),[quality,setQuality]=useState(false),[dimensions,setDimensions]=useState(['','','']),[receipt,setReceipt]=useState<{version:number;sha256:string;source_revision:number}|null>(null);
 const [measurements,setMeasurements]=useState(emptyMeasurements),[admission,setAdmission]=useState<Admission|null>(null);
 const camera=useRef<HTMLInputElement>(null),files=useRef<HTMLInputElement>(null),creating=useRef('');
 async function json(path:string,body?:unknown){const r=await fetch(base+path,{method:body?'POST':'GET',cache:'no-store',headers:{'content-type':'application/json'},...(body?{body:JSON.stringify(body)}:{})});const value=await r.json();if(!r.ok)throw new Error(value.error||'Capture unavailable.');return value}
 function adopt(value:Capture){setCapture(value);setCoverage(false);setQuality(false);history.replaceState(null,'','?capture='+value.id)}
 async function open(id:string){setBusy(true);try{const value:Capture=await json(id);adopt(value);setReceipt(value.handoff);setAdmission(null);if(!capture&&value.handoff){const saved=await json(id+'/handoff/'+value.handoff.version);setDimensions(saved.manifest.dimensions_mm.map(String));setMeasurements(measurementDraft(saved.manifest.measurements));setAdmission(saved.admission??null);}setAttempt(old=>old&&value.photos.some(p=>p.upload_id===old.id)?null:old);setStatus('Saved progress loaded. Review the current photos before continuing.')}catch(e){setStatus((e as Error).message)}finally{setBusy(false)}}
 useEffect(()=>{setReady(true);if(initialId&&/^[a-f0-9-]{36}$/.test(initialId))void open(initialId)},[]);
 useEffect(()=>{if(!busy&&!attempt&&!reviewDirty)return;const guard=(e:BeforeUnloadEvent)=>{e.preventDefault();e.returnValue=''};window.addEventListener('beforeunload',guard);return()=>window.removeEventListener('beforeunload',guard)},[busy,attempt,reviewDirty]);
 async function create(){setBusy(true);try{creating.current ||= crypto.randomUUID();const value:Capture=await json(creating.current,{product_id:product});adopt(value);setSets(old=>[value,...old.filter(s=>s.id!==value.id)]);creating.current='';setStatus('Capture set saved. Add photos in ring order.')}catch(e){setStatus((e as Error).message)}finally{setBusy(false)}}
 async function upload(value:Capture,pending:Pending){setAttempt(pending);const response=await fetch(base+value.id+'/photos/'+pending.slot+'/'+pending.id,{method:'POST',body:pending.blob,cache:'no-store',headers:{'x-capture-sha256':pending.sha,'x-capture-revision':String(pending.revision)}});const result=await response.json();if(!response.ok)throw new Error(result.error||'Upload not confirmed. Check saved progress.');adopt(result);setAttempt(null);return result as Capture}
 async function add(selected:FileList|null){if(!capture||!selected?.length||busy)return;setBusy(true);let current=capture;
  try{for(const file of Array.from(selected).slice(0,retake===null?64:1)){const slot=retake??Array.from({length:64},(_,i)=>i).find(i=>!current.photos.some(p=>p.slot===i));if(slot===undefined)break;
   if(!['image/jpeg','image/png'].includes(file.type)||file.size>20_000_000)throw new Error('Choose JPEG or PNG photos at most 20 MB each.');
   setStatus(`Checking and saving photo ${slot+1} of 64…`);const {blob}=await prepare(file);const sha=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',await blob.arrayBuffer())),x=>x.toString(16).padStart(2,'0')).join('');
   current=await upload(current,{blob,slot,id:crypto.randomUUID(),sha,revision:current.revision});
  }setRetake(null);setStatus('Photos saved. Review each ring and any quality warnings.')}catch(e){setStatus((e as Error).message+' Unconfirmed photos stay in this tab; check saved progress before retrying.')}finally{setBusy(false);if(files.current)files.current.value='';if(camera.current)camera.current.value=''}}
 async function retry(){if(!capture||!attempt)return;setBusy(true);try{await upload(capture,{...attempt,revision:capture.revision});setStatus('Attempted photo saved. Review coverage again.');setRetake(null)}catch(e){setStatus((e as Error).message)}finally{setBusy(false)}}
 async function prepareSaved(){if(!capture||!receipt||!capture.preparation)return;setBusy(true);try{const job=await json(capture.id+'/handoff/'+receipt.version+'/prepare',{sha256:receipt.sha256});setCapture({...capture,preparation:{...capture.preparation,job}});setStatus(job.status==='draft'?'Prepared result saved as a draft. Open model review; nothing was approved.':job.status==='failed'?'This handoff did not pass model checks. Review the source and save a corrected handoff.':'Preparation is pending. Check or retry this same saved handoff.')}catch(e){setStatus((e as Error).message)}finally{setBusy(false)}}
 async function checkAdmission(){if(!capture||!receipt)return;setBusy(true);try{const saved=await json(capture.id+'/handoff/'+receipt.version);if(saved.sha256!==receipt.sha256)throw new Error('Saved handoff identity changed. Reopen that exact version.');setAdmission(saved.admission??{state:'not_enabled',message:'Forge preparation is not enabled for this handoff.'});setStatus('Execution admission checked. No job was submitted.')}catch(e){setAdmission({state:'denied',message:'Admission could not be verified.'});setStatus((e as Error).message)}finally{setBusy(false)}}
 async function save(){if(!capture)return;setBusy(true);try{const measured=reviewedMeasurements(measurements);const result=await json(capture.id+'/handoff',{revision:capture.revision,dimensions_mm:dimensions.map(Number),coverage_reviewed:coverage,quality_reviewed:quality,...(measured?{measurements:measured}:{})});const saved={version:result.version,sha256:result.sha256,source_revision:result.manifest.source_revision};setReceipt(saved);setCapture({...capture,handoff:saved,preparation:capture.preparation?{...capture.preparation,job:null}:null});setReviewDirty(false);setAdmission(null);setStatus('Capture handoff saved. No model was reconstructed or approved.')}catch(e){setStatus((e as Error).message)}finally{setBusy(false)}}
 return <>
  <p>Private capture review uses 64 photos: 24 low, 24 middle and 16 high. Use a stationary camera and even, diffuse light for neutral studio equipment. Saved photos resume across reloads; files not yet uploaded must be selected again.</p>
  {!capture&&<><form onSubmit={e=>{e.preventDefault();void create()}}><label>Product code<input disabled={!ready} required maxLength={40} pattern="[A-Za-z0-9][A-Za-z0-9_.-]*" value={product} onChange={e=>{setProduct(e.target.value);creating.current=''}}/></label><button disabled={busy||!ready}>Start capture set</button></form><h2>Resume a capture set</h2><p>Latest 100 sets in this organisation.</p><ul>{sets.map(s=><li key={s.id}><button disabled={busy} onClick={()=>void open(s.id)}>{s.product_id} · {s.id}</button></li>)}</ul></>}
  <p role="status" aria-live="polite">{status}</p>
  {capture&&<>
   <h2>{capture.product_id}: capture coverage</h2><p>Capture set: <code>{capture.id}</code> · revision {capture.revision}</p><p>{capture.photos.length} of 64 positions saved. {new Set(capture.photos.map(p=>p.sha256)).size} distinct photos.</p>
   <button disabled={busy} onClick={()=>void open(capture.id)}>Check saved progress</button>
   {attempt&&<section aria-label="Unconfirmed photo"><p>Photo {attempt.slot+1} was not confirmed. Checking progress resolves a lost response without saving a duplicate. If another tab changed this position, retry explicitly replaces its current photo and preserves the older version.</p><button disabled={busy} onClick={()=>void retry()}>Retry attempted photo in this position</button><button disabled={busy} onClick={()=>{setAttempt(null);setStatus('Unsaved attempt discarded. Saved photos are unchanged.')}}>Discard unsaved attempt</button></section>}
   <label>{retake===null?'Photos in ring order':`Replacement for photo ${retake+1}`}<input ref={files} aria-label="Capture photos" type="file" accept="image/jpeg,image/png" multiple={retake===null} disabled={busy||!!attempt} onChange={e=>void add(e.target.files)}/></label>
   <input ref={camera} type="file" accept="image/jpeg,image/png" capture="environment" hidden onChange={e=>void add(e.target.files)}/>
   <button disabled={busy||!!attempt||(capture.photos.length===64&&retake===null)} onClick={()=>camera.current?.click()}>{retake===null?'Take next photo':'Take replacement photo'}</button>
   {retake!==null&&<button disabled={busy} onClick={()=>setRetake(null)}>Cancel retake</button>}
   {RINGS.map((ring,index)=><section key={index} aria-label={`Ring ${index+1} coverage`}><h3>Ring {index+1}: {capture.photos.filter(p=>where(p.slot).ring===index).length} of {ring.shots} saved</h3><p>Camera {ring.camera}; turn {ring.step} degrees between photos.</p><ol className="three-shots three-capture-review">{capture.photos.filter(p=>where(p.slot).ring===index).map(p=><li key={p.upload_id}><img loading="lazy" width={120} height={120} src={base+capture.id+'/photos/'+p.upload_id} alt={`Ring ${index+1}, position ${where(p.slot).shot+1}`}/><p>{capture.photos.filter(other=>other.sha256===p.sha256).length>1?'Repeated photo: retake this position with its own view.':p.warning||'No automatic quality warning.'}</p><button disabled={busy||!!attempt} onClick={()=>{setRetake(p.slot);files.current?.focus()}}>Retake photo {p.slot+1}</button></li>)}</ol></section>)}
   <section aria-label="Review capture handoff"><h2>Review capture handoff</h2><p>Automatic checks cannot prove geometric coverage or reconstruct a model. Inspect every ring before saving this version for later preparation.</p>
    <form onSubmit={e=>{e.preventDefault();void save()}}><div className="three-fields">{['Width','Height','Depth'].map((name,i)=><label key={name}>{name} (mm)<input aria-label={name+' (mm)'} type="number" disabled={busy} min="0.01" max="100000" step="0.01" required value={dimensions[i]} onChange={e=>{setReviewDirty(true);setDimensions(old=>old.map((n,j)=>j===i?e.target.value:n))}}/></label>)}</div>
     <MeasurementFields value={measurements} disabled={busy} onChange={value=>{setMeasurements(value);setReviewDirty(true);setAdmission(null)}}/>
     <label className="three-check"><input type="checkbox" disabled={busy} checked={coverage} onChange={e=>{setReviewDirty(true);setCoverage(e.target.checked)}}/>I reviewed all three rings for complete coverage.</label><label className="three-check"><input type="checkbox" disabled={busy} checked={quality} onChange={e=>{setReviewDirty(true);setQuality(e.target.checked)}}/>I checked focus, lighting and every photo warning.</label><button disabled={busy||!!attempt||capture.photos.length!==64||new Set(capture.photos.map(p=>p.sha256)).size!==64||!coverage||!quality}>Save capture handoff</button>
    </form>
    {receipt&&receipt.source_revision!==capture.revision&&<p role="note">Photos changed since the saved handoff. Review coverage and save a new version.</p>}
    {receipt&&<p>Saved handoff version {receipt.version}. <a href={base+capture.id+'/handoff/'+receipt.version} download={'capture-handoff-v'+receipt.version+'.json'}>Download saved handoff</a><br/>Checksum: <code>{receipt.sha256}</code>. This handoff preserves the reviewed photos; preparing a result never approves it.</p>}
    {receipt&&<section aria-label="Forge execution admission"><h3>Forge admission for saved handoff version {receipt.version}</h3>
     <p>Measurements are bound to this handoff checksum. A server-selected engine, budget and existing tenant approval are separate. This page cannot edit that authority or submit a Forge job.</p>
     <button disabled={busy||reviewDirty||!!attempt} onClick={()=>void checkAdmission()}>Check execution admission</button>
     {admission&&<p role="status">{({not_enabled:'Not enabled',pending:'Pending',denied:'Denied',ready:'Approved for this exact handoff'})[admission.state]}: {admission.message}</p>}
    </section>}
    {receipt&&<section aria-label="Prepare saved handoff">
     <h3>Prepare saved handoff version {receipt.version}</h3>
     {!capture.preparation?<p>Private preparation is unavailable. Your saved photos and handoff are preserved.</p>:<>
      <p>{capture.preparation.evidence_kind==='deterministic-fixture'?'Deterministic fixture — real reconstruction is unverified. This adapter returns synthetic geometry, not a reconstruction of these photos.':'Local CPU preparation. A result still needs model review.'}</p>
      <p>Only saved handoff version {receipt.version} will be used. Later photo changes are preserved separately. Checking or retrying keeps the same model identity.</p>
      <button disabled={busy||!!attempt||reviewDirty} onClick={()=>void prepareSaved()}>Check or retry preparation</button>
      {capture.preparation.job&&<><p>Model preparation: {capture.preparation.job.status}. Model ID: <code>{capture.preparation.job.id}</code></p>
       {capture.preparation.job.status==='draft'&&!busy&&!attempt&&!reviewDirty&&<a href={'/rig/admin/three-d#model-'+capture.preparation.job.id}>Review prepared model</a>}
      </>}
     </>}
    </section>}
   </section>
  </>}
 </>;
}
