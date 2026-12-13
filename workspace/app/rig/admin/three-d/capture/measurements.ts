export type AnchorDraft={name:string;values:string[]};
export type MeasurementDraft={enabled:boolean;frame:string;anchors:AnchorDraft[];reviewed:boolean};
export type Measurements={units:'mm';coordinate_frame:string;anchors:Record<string,{position_mm:number[];quaternion:number[]}>;reviewed:true};
export const emptyMeasurements=():MeasurementDraft=>({enabled:false,frame:'',anchors:[],reviewed:false});
export function reviewedMeasurements(draft:MeasurementDraft):Measurements|undefined{
 if(!draft.enabled)return undefined;
 if(!draft.reviewed||!draft.frame.trim()||draft.frame.length>160||draft.anchors.length<1||draft.anchors.length>4)throw new Error('Describe the measured origin and axes, add one to four points, and review the measurements.');
 const anchors:Measurements['anchors']=Object.create(null);
 for(const row of draft.anchors){
  if(!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/.test(row.name)||Object.hasOwn(anchors,row.name))throw new Error('Give each measured point a different simple name.');
  if(row.values.length!==7||row.values.some(v=>!v.trim()||!Number.isFinite(Number(v))))throw new Error('Enter all measured positions and orientation values. Empty fields are not zero.');
  const values=row.values.map(Number),position=values.slice(0,3),quaternion=values.slice(3);
  if(position.some(v=>Math.abs(v)>100000)||Math.abs(quaternion.reduce((sum,v)=>sum+v*v,0)-1)>0.001)throw new Error('Use positions in millimetres within the supported bounds and a measured unit quaternion.');
  anchors[row.name]={position_mm:position,quaternion};
 }
 return {units:'mm',coordinate_frame:draft.frame,anchors,reviewed:true};
}
export function measurementDraft(saved?:Measurements):MeasurementDraft{
 return saved?{enabled:true,frame:saved.coordinate_frame,anchors:Object.entries(saved.anchors).map(([name,a])=>({name,values:[...a.position_mm,...a.quaternion].map(String)})),reviewed:false}:emptyMeasurements();
}
