import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp,writeFile,rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createHash } from 'node:crypto';
import { assistantImport } from '../src/import.mjs';

test('import resumes upload, previews, confirms selected content, and follows progress',async()=>{
  const dir=await mkdtemp(join(tmpdir(),'opli-import-')),id='00000000-0000-4000-8000-000000000001';
  try {
    const bytes=Buffer.alloc(1024*1024+4,7),file=join(dir,'history.zip');
    await writeFile(file,bytes);
    let confirmed=false, offset=1024*1024, chunks=0;
    const tank={json:async(path,body,method)=>{
      if(path.endsWith('/imports/upload')){
        assert.equal(body.sha256,createHash('sha256').update(bytes).digest('hex'));
        return {id,received:offset};
      }
      if(path.endsWith('/upload')){
        assert.equal(body.position,offset);assert.deepEqual(Buffer.from(body.data,'base64'),bytes.subarray(offset));
        chunks++;offset=bytes.length;return {received:offset};
      }
      if(path.endsWith('/preview')) return {state:'preview',preview:{counts:{},date_range:[null,null],unread:[],largest:[]}};
      if(path.endsWith('/confirm')){assert.deepEqual(body.selection,{conversations:null});confirmed=true;return {};}
      if(path.endsWith('/status')) return {id,state:'complete',received:offset,bytes:offset,processed:7};
      if(method==='DELETE')return {id,state:'deleting'};
      throw new Error('unexpected request');
    }};
    const io={interactive:false,write(){}};
    await assistantImport([file,'--source','chatgpt'],tank,io,String);assert.equal(confirmed,false);
    await assistantImport([file,'--yes','--only','conversations'],tank,io,String);assert.equal(confirmed,true);
    assert.equal(chunks,1);
    assert.equal((await assistantImport(['delete',id],tank,io,String)).state,'deleting');
  } finally {await rm(dir,{recursive:true,force:true});}
});
