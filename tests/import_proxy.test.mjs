import test from 'node:test';
import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
process.env.COMMAND_TEST_TOOLS ??= fileURLToPath(new URL('../workspace/node_modules', import.meta.url));
const { workspace } = await import('./command_acceptance_20261031/workspace_loader.cjs');
const id='00000000-0000-4000-8000-000000000001';
const cases=[['GET','imports/status'],['GET',`imports/${id}/status`],['GET',`imports/${id}/preview`],
  ['POST','imports/upload'],['POST',`imports/${id}/upload`],['POST',`imports/${id}/confirm`],['DELETE',`imports/${id}`]];

test('import proxy checks region, method and exact path on every import operation',async()=>{
  let calls=0;
  const load=workspace({env:{TANK_URL:'http://fake-tank:8000'},fetch:async(url,init)=>{
    calls++;
    assert.deepEqual(Object.keys(init.headers).sort(), ['Authorization','Content-Type']);
    return Response.json({});
  }});
  const proxy=load('lib/tank.ts').personalCommandRequest;
  async function send(method,path,region='us-east'){
    const request=new Request('https://app.tervory.com/v1/command/'+path,{method,
      headers:{host:'app.tervory.com','content-type':'application/json',authorization:`Bearer tv1.${region}.${'1'.repeat(32)}.${'a'.repeat(43)}`},
      body:method==='GET'?undefined:'{}'});
    const res=await proxy(request,path.split('/')); await res.text(); return res.status;
  }
  for(const [method, path] of cases){
    const seen=calls;
    assert.equal(await send(method,path,'za'),403);
    assert.equal(await send('PATCH',path),404);
    assert.equal(await send(method,path+'/extra'),404);
    assert.equal(calls,seen);
    assert.equal(await send(method,path),200);
    assert.equal(calls,seen+1);
  }
});
