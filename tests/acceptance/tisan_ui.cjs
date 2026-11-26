/* Offline browser fixtures for the actual Tisan TSX and server actions.
   Only Trigger sign-in, Next navigation/cache and Tank HTTP boundaries are replaced. */
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { createRequire } = require('node:module');
const root = path.resolve(__dirname, '../..');
const template = path.join(root, 'agents/tisan/templates/next-site');
const ts = require(path.join(root, 'workspace/node_modules/typescript'));
const { chromium } = require(process.env.TISAN_TEST_PLAYWRIGHT || path.join(template, 'node_modules/playwright'));
const row = process.env.TISAN_ACCEPTANCE_ROW;
const modules = new Map();
function bundle(file) {
  file = path.resolve(file);
  if (modules.has(file)) return file;
  modules.set(file, '');
  let code = fs.readFileSync(file, 'utf8');
  if (/\.tsx?$/.test(file)) code = ts.transpileModule(code, {compilerOptions: {
    module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020,
  }}).outputText;
  const deps = {};
  for (const match of code.matchAll(/require\(["']([^"']+)["']\)/g)) {
    const name = match[1];
    if (['next/navigation', 'next/cache', '@/lib/tenant', '@/lib/tank', '@/lib/trigger'].includes(name)) { deps[name] = name; continue; }
    let target;
    if (name.startsWith('.')) {
      const base = path.resolve(path.dirname(file), name);
      target = ['', '.ts', '.tsx', '.js', '/index.js'].map(x=>base+x).find(x=>fs.existsSync(x)&&fs.statSync(x).isFile());
    } else target = createRequire(path.join(template, 'package.json')).resolve(name);
    assert(target, `Cannot resolve ${name}`);
    deps[name] = bundle(target);
  }
  modules.set(file, `function(module,exports,load){const require=n=>load(${JSON.stringify(deps)}[n]);\n${code}\n}`);
  return file;
}
const entry = bundle(path.join(root, 'workspace/app/tisan/tisan.tsx'));
const react = bundle(createRequire(path.join(template, 'package.json')).resolve('react'));
const client = bundle(createRequire(path.join(template, 'package.json')).resolve('react-dom/client'));
const panelModel = bundle(path.join(root, 'workspace/app/tisan/vault-model.ts'));
const script = `(()=>{const process={env:{NODE_ENV:'development'}};const table={${[...modules].map(([k,v])=>JSON.stringify(k)+':'+v).join(',')}};
const cached={};window.calls=[];const panel={enabled:${!['T01','T02'].includes(row)},message:null,secrets:[],files:[],links:[],connections:[]};
const tank={}; for(const name of ['saveVaultSecret','removeVaultSecret','uploadVaultFiles','removeVaultFile','addVaultLink','removeVaultLink','addVaultConnection','removeVaultConnection']) tank[name]=async(...args)=>{
 window.calls.push({name,args:args.map(v=>v instanceof FormData?'placeholder-form':v)});
 if(name==='saveVaultSecret') panel.secrets=[{name:args[4],purpose:args[5],mask:'••••••••',savedAt:null}];
 if(name==='removeVaultSecret') panel.secrets=[];
 if(name==='uploadVaultFiles') panel.files=[{id:'placeholder-file',name:'placeholder.csv',type:'CSV',size:24,rows:1,pages:null,uploadedAt:'',status:'saved'}];
 if(name==='removeVaultFile') panel.files=[];
 if(name==='addVaultLink') panel.links=[{id:'placeholder-link',url:args[4],label:args[5],frequency:args[6],lastChecked:null,status:'saved'}];
 if(name==='removeVaultLink') panel.links=[];
 if(name==='addVaultConnection') panel.connections=[{id:'placeholder-connection',name:args[4],serverUrl:args[5],authType:args[6],hasToken:true,status:'saved',lastUsed:null}];
 if(name==='removeVaultConnection') panel.connections=[];
 return {}; };
const id='00000000-0000-4000-a000-000000000001';
let saved=false;
tank.commandRequest=async (actor,path,init={})=>{
 if (window.realCommand) {
   const reply = await window.realCommand(path, init.body || null);
   return Response.json(reply.data, {status:reply.status});
 }
 if(path.startsWith('tisan/builds?')) { window.reads=(window.reads||[]).concat(path); return Response.json({items:saved?[{id,name:'placeholder founder site',brief:'placeholder founder site',stage:window.stage,result:null,url:window.stagedUrl||null,build:null}]:[],pages:[],more:false}); }
 const body=JSON.parse(init.body);
 window.calls.push({path,body});
 if(path==='threads') return Response.json({thread_id:id});
 if(path==='threads/'+id+'/actions' && body.tool==='tisan.request') return Response.json({card_id:id});
 if(path==='cards/'+id && body.action==='confirm'){saved=true;window.stage='requested';return Response.json({tool:'tisan.request',status:'confirmed',result:{request_id:id}});}
 throw Error('unexpected build action');
};
const stubs={'@/lib/trigger':{triggerIdentity:async t=>({...t,tenantAdmin:true})},'next/navigation':{usePathname:()=>'/tisan',useRouter:()=>({refresh:()=>window.render()})},'next/cache':{revalidatePath:()=>{}},'@/lib/tenant':{activeTenant:async()=>({tenantId:'placeholder-tenant',userId:'placeholder-founder'})},'@/lib/tank':tank};
function load(id){if(stubs[id])return stubs[id];if(cached[id])return cached[id].exports;const m={exports:{}};cached[id]=m;table[id](m,m.exports,load);return m.exports;}
const React=load(${JSON.stringify(react)}), dom=load(${JSON.stringify(client)}),{Tisan}=load(${JSON.stringify(entry)});
const off=load(${JSON.stringify(panelModel)}).offPanel();const app=dom.createRoot(document.getElementById('root'));
window.render=()=>app.render(React.createElement(Tisan,{plugins:panel.enabled?{...panel}:off,accountName:'placeholder founder workspace',canApproveGold:window.founder === true}));window.render();})();`;
if (process.argv[2] === '--browser-script') {
  process.stdout.write(script);
} else (async()=>{
 const browser=await chromium.launch({headless:true,args:['--no-sandbox']});
 try {
  const page=await browser.newPage({viewport:{width:1440,height:1000}});
  page.setDefaultTimeout(10000);
  await page.route('http://127.0.0.1/tisan',r=>r.fulfill({contentType:'text/html',body:'<div id="root"></div>'}));
  await page.goto('http://127.0.0.1/tisan');
  const requests=[];await page.route('**/*',route=>{
    const url=new URL(route.request().url());
    if(url.origin==='http://127.0.0.1' && url.pathname.startsWith('/brand/')) {
      const asset=path.join(root,'workspace/public/brand',path.basename(url.pathname));
      return route.fulfill({path:asset});
    }
    requests.push(route.request().url());return route.abort();});
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.setContent('<div id="root"></div>');
  await page.addStyleTag({content:fs.readFileSync(path.join(root,'workspace/app/tisan/tisan.css'),'utf8')});
  await page.addScriptTag({content:script});
  await page.getByRole('button',{name:'Overview',exact:true}).waitFor();
  if(row==='T01') {
   for(const label of ['Builds','Design','Tests']) {
    await page.getByRole('button',{name:label,exact:true}).first().click();
    await page.getByText('No builds yet.',{exact:true}).waitFor();
    assert.equal(await page.getByText('No builds yet.',{exact:true}).count(),1);
   }
   await page.getByRole('button',{name:'Overview',exact:true}).click();
   await page.getByPlaceholder('Search builds, pages and tests').fill('placeholder absent');
   assert.equal(await page.getByText('No builds yet.',{exact:true}).count(),1);
   await page.getByRole('button',{name:'Start build',exact:true}).click();
   await page.getByLabel('What should Tisan build?').fill('placeholder founder site');
   await page.getByRole('dialog').getByRole('button',{name:'Start build',exact:true}).click();
   // The buyer's detail view shows only the approved page 17 states.
   const detail=page.locator('.build-state');
   await detail.getByRole('heading',{name:'Waiting for approval',exact:true}).waitFor();
   assert.equal(await detail.getByRole('status').innerText(),"Building starts once it's approved.");
   assert(await page.evaluate(()=>window.reads.includes('tisan/builds?request_id=00000000-0000-4000-a000-000000000001')));
   assert.equal(await page.evaluate(()=>location.search),'?build=00000000-0000-4000-a000-000000000001');
   assert.equal(await detail.getByRole('button',{name:'Start build'}).count(),0);
   for(const [stage,title,body] of [['queued','Queued','Your build starts soon.'],['build','Building','Your staging site is being built.'],
     ['awaiting_promote','Ready to review','Your staging site is ready.'],['blocked',"This build didn't finish",'Nothing was published. Your request is saved.']]) {
    await page.evaluate(s=>{window.stage=s;},stage);
    await detail.getByRole('heading',{name:title,exact:true}).waitFor();
    assert.equal(await detail.getByRole('status').innerText(),body);
    assert.deepEqual((await detail.innerText()).split('\n').filter(Boolean),['Tisan','Builds',title,body]);
   }
   await page.evaluate(()=>{window.stage='awaiting_promote';window.stagedUrl='https://placeholder-stage.invalid/';});
   const open=detail.getByRole('link',{name:'Open staging site',exact:true});
   await open.waitFor();
   assert.equal(await open.getAttribute('href'),'https://placeholder-stage.invalid/');
   await page.evaluate(()=>{window.stage='unavailable';});
   await detail.getByText('Builds are unavailable. Please try again.',{exact:true}).waitFor();
   assert.deepEqual((await detail.innerText()).split('\n').filter(Boolean),['Tisan','Builds','Builds are unavailable. Please try again.']);
   const writes=await page.evaluate(()=>window.calls);
   assert.equal(writes.length,3);
   assert.equal(writes[1].body.arguments.request,'placeholder founder site');
   assert.deepEqual(writes[2].body,{action:'confirm'});
  } else {
   await page.getByRole('button',{name:'Plugins',exact:true}).click();
   const popup=page.locator('.popup').first();
   if(row==='T02') {
    assert(await page.getByText('This vault is off. Turn it on in Tank.',{exact:true}).first().isVisible());
    assert.deepEqual(await page.evaluate(()=>window.calls),[]);
   } else {
    const tabs={T03:'API keys',T04:'Files',T05:'Source links',T06:'MCP connections'};
    await popup.getByRole('tab',{name:tabs[row],exact:true}).click();
    if(row==='T03') {
     await popup.getByLabel('Tool name',{exact:true}).fill('placeholder-tool');
     await popup.getByLabel('Tool key',{exact:true}).fill('placeholder-key');
     await popup.getByRole('button',{name:'Save key',exact:true}).click();
     await popup.getByText('Saved. The key is hidden and will not be shown again.',{exact:true}).waitFor();
     assert(!(await page.locator('body').innerText()).includes('placeholder-key'));
    } else if(row==='T04') {
     await popup.locator('input[type=file]').setInputFiles({name:'placeholder.csv',mimeType:'text/csv',buffer:Buffer.from('name\nplaceholder\n')});
     await popup.getByText('Saved.',{exact:true}).waitFor();
     await popup.getByText('placeholder.csv',{exact:true}).waitFor();
    } else if(row==='T05') {
     await popup.getByLabel('Link',{exact:true}).fill('https://placeholder.invalid/');
     await popup.getByLabel('Label (optional)',{exact:true}).fill('placeholder source');
     await popup.getByRole('button',{name:'Add link',exact:true}).click();
     await popup.getByText('Saved.',{exact:true}).waitFor();
    } else {
     await popup.getByLabel('Name',{exact:true}).fill('placeholder MCP');
     await popup.getByLabel('Server URL',{exact:true}).fill('https://placeholder.invalid/mcp');
     await popup.locator('input[type=password]').fill('placeholder-token');
     await popup.getByRole('button',{name:'Add connection',exact:true}).click();
     await popup.getByText('Saved. A token is hidden and will not be shown again.',{exact:true}).waitFor();
     assert(!(await page.locator('body').innerText()).includes('placeholder-token'));
    }
    await popup.getByRole('button',{name:row==='T06'?'Disconnect':'Remove',exact:true}).click();
    await popup.getByText('Removed.',{exact:true}).waitFor();
    const calls=await page.evaluate(()=>window.calls);
    assert.equal(calls.length,2);
    assert.deepEqual(calls.map(c=>c.name),{T03:['saveVaultSecret','removeVaultSecret'],T04:['uploadVaultFiles','removeVaultFile'],T05:['addVaultLink','removeVaultLink'],T06:['addVaultConnection','removeVaultConnection']}[row]);
    assert(calls.every(c=>JSON.stringify(c.args.slice(0,4))===JSON.stringify(['tisan.vault','tisan','placeholder-tenant','placeholder-founder'])));
   }
  }
  assert.deepEqual(errors,[]);assert(requests.every(url=>!/^https?:/.test(url)));
  console.log(row+' passed');
 } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
