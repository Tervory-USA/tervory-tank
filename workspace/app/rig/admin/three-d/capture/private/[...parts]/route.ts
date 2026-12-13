import {administrator} from '../../../server';
import {rigCaptureRequest} from '@/lib/tank';
const headers={'cache-control':'private, no-store','x-content-type-options':'nosniff'};
async function proxy(request:Request,context:{params:Promise<{parts:string[]}>}){
 try{
  const actor=await administrator(),path=(await context.params).parts.join('/'),method=request.method as 'GET'|'POST';
  let body:ArrayBuffer|undefined;
  const upload=method==='POST'&&path.includes('/photos/'),limit=upload?20_000_000:2048;
  if(method==='POST'){
   const origin=request.headers.get('origin');if(!origin||new URL(origin).host!==request.headers.get('host'))throw new Error();
   if(Number(request.headers.get('content-length'))>limit)return Response.json({error:'The file exceeds its limit.'},{status:413,headers});
   const reader=request.body?.getReader(),parts:Uint8Array[]=[];let size=0;
   if(reader)while(true){const chunk=await reader.read();if(chunk.done)break;size+=chunk.value.byteLength;if(size>limit){await reader.cancel();return Response.json({error:'The file exceeds its limit.'},{status:413,headers})}parts.push(chunk.value)}
   const bytes=new Uint8Array(size);let offset=0;for(const chunk of parts){bytes.set(chunk,offset);offset+=chunk.length}body=bytes.buffer;
  }
  const response=await rigCaptureRequest(actor.tenantId,actor.userId,path,method,body,upload?{sha:request.headers.get('x-capture-sha256')??'',revision:request.headers.get('x-capture-revision')??''}:undefined);
  const bytes=await response.arrayBuffer(),media=response.headers.get('content-type')?.split(';')[0];
  if(bytes.byteLength>20_000_000||!['application/json','image/jpeg','image/png'].includes(media??''))throw new Error();
  return new Response(bytes,{status:response.status,headers:{...headers,'content-type':media!}});
 }catch{return Response.json({error:'Private capture unavailable. Check your organisation and try again.'},{status:403,headers})}
}
export const GET=proxy,POST=proxy;
