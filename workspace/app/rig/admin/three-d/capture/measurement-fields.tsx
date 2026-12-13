"use client";
import type {MeasurementDraft} from './measurements';
export function MeasurementFields({value,disabled,onChange}:{value:MeasurementDraft;disabled:boolean;onChange:(value:MeasurementDraft)=>void}){
 function update(next:MeasurementDraft){onChange({...next,reviewed:false})}
 return <fieldset disabled={disabled}><legend>Measured attachment points for Forge</legend>
  <label><input type="checkbox" checked={value.enabled} onChange={e=>update({...value,enabled:e.target.checked})}/>Include measured attachment points in this handoff</label>
  <p>These are measurements, not execution authority. Saving never approves or starts reconstruction. Leave unchecked for the existing photo-only handoff.</p>
  {value.enabled&&<>
   <label>Physical origin and positive X, Y and Z directions<input required maxLength={160} value={value.frame} onChange={e=>update({...value,frame:e.target.value})}/></label>
   <p>Positions use millimetres in this measured coordinate frame. Orientation uses a unit quaternion in x, y, z, w order. Enter measured values; do not guess missing values. No orientation is filled in automatically.</p>
   {value.anchors.map((anchor,i)=><fieldset key={i}><legend>Measured point {i+1}</legend>
    <label>Point name<input required maxLength={64} pattern="[A-Za-z0-9][A-Za-z0-9_.-]*" value={anchor.name} onChange={e=>update({...value,anchors:value.anchors.map((a,j)=>j===i?{...a,name:e.target.value}:a)})}/></label>
    <div className="three-fields">{['X (mm)','Y (mm)','Z (mm)','Orientation x','Orientation y','Orientation z','Orientation w'].map((label,k)=><label key={label}>{label}<input type="number" step="any" required min={k<3?-100000:-1} max={k<3?100000:1} value={anchor.values[k]} onChange={e=>update({...value,anchors:value.anchors.map((a,j)=>j===i?{...a,values:a.values.map((v,n)=>n===k?e.target.value:v)}:a)})}/></label>)}</div>
    <button type="button" onClick={()=>update({...value,anchors:value.anchors.filter((_,j)=>i!==j)})}>Remove measured point {i+1}</button>
   </fieldset>)}
   <button type="button" disabled={value.anchors.length>=4} onClick={()=>update({...value,anchors:[...value.anchors,{name:'',values:Array(7).fill('')}]})}>Add measured point</button>
   <label className="three-check"><input type="checkbox" checked={value.reviewed} onChange={e=>onChange({...value,reviewed:e.target.checked})}/>I reviewed these measured points, units, origin and orientations for this capture.</label>
  </>}
 </fieldset>;
}
