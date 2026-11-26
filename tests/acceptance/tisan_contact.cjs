/* Two real HTTP submissions with one browser-generated form identity. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const net = require('node:net');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {randomUUID} = require('node:crypto');
const {DatabaseSync} = require('node:sqlite');
const {createRequire} = require('node:module');

module.exports = async function contact(template) {
  const req = createRequire(path.join(template, 'package.json'));
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'tisan-contact-'));
  const app = path.join(tmp, 'project'), inbox = path.join(tmp, 'inbox');
  fs.cpSync(template, app, {recursive:true, filter:file=> !['node_modules','.next','test-results'].includes(path.basename(file))});
  fs.symlinkSync(path.join(template, 'node_modules'), path.join(app, 'node_modules'), 'dir');
  fs.writeFileSync(inbox, 'unavailable');
  const listener = net.createServer();
  listener.listen(0,'127.0.0.1'); await once(listener,'listening');
  const port = listener.address().port;
  await new Promise(resolve=>listener.close(resolve));
  const origin = 'http://127.0.0.1:' + port;
  const server = spawn(process.execPath, [req.resolve('next/dist/bin/next'),'dev','-H','127.0.0.1','-p',String(port)], {
    cwd:app, detached:true, stdio:'ignore', env:{...process.env, NEXT_TELEMETRY_DISABLED:'1', TISAN_ENQUIRY_DIR:inbox, TISAN_CONTACT_TRUST_PROXY:'1'}
  });
  let browser;
  try {
    for(let i=0;i<150;i++){
      try { if ((await fetch(origin + '/contact')).ok) break; } catch {}
      await new Promise(resolve=>setTimeout(resolve,200));
    }
    browser = await req('playwright').chromium.launch({headless:true,args:['--no-sandbox']});
    const page = await browser.newPage();
    await page.goto(origin + '/contact');
    await page.getByLabel('Name',{exact:true}).fill('Visitor');
    await page.getByLabel('Email',{exact:true}).fill('visitor@example.invalid');
    await page.getByLabel('Message',{exact:true}).fill('My enquiry');
    const id = await page.locator('[name=submission]').inputValue();
    const form = {submission:id, name:'Visitor', email:'visitor@example.invalid', message:'My enquiry'};
    const post = (values,ip='127.0.0.1')=>fetch(origin+'/api/contact', {
      method:'POST', body:new URLSearchParams(values), headers:{'x-real-ip':ip}
    });
    const failed = page.waitForResponse(r=>r.url().endsWith('/api/contact') && r.status()===503);
    await page.getByRole('button',{name:'Send'}).click();
    await failed;
    await page.getByRole('heading',{name:"Your message wasn't sent",exact:true}).waitFor();
    await page.getByRole('button',{name:'Try again',exact:true}).waitFor();
    assert.equal(await page.getByLabel('Message',{exact:true}).inputValue(), form.message);
    const retried = page.waitForResponse(r=>r.url().endsWith('/api/contact') && r.status()===202);
    fs.unlinkSync(inbox); fs.mkdirSync(inbox);
    assert.deepEqual(await (await retried).json(),{ok:true});
    await page.getByRole('heading',{name:'Your message is sent',exact:true}).waitFor();
    const replay = await Promise.all([post(form),post(form)]);
    assert.deepEqual(replay.map(r=>r.status),[202,202]);
    assert.equal((await post({...form,message:'Changed'})).status,409);
    assert.equal((await post({...form,submission:randomUUID(),website:'bot'})).status,400);
    const db = new DatabaseSync(path.join(inbox,'next-site','enquiries.sqlite'),{readOnly:true});
    try {
      const stored = db.prepare('SELECT submission,name,email,message FROM enquiries').all();
      assert.deepEqual(stored.map(r=>({...r})),[form]);
      for (let i=0;i<10;i++) assert.equal((await post({...form,submission:randomUUID()},'192.0.2.1')).status,202);
      assert.equal((await post({...form,submission:randomUUID()},'192.0.2.1')).status,429);
      assert.equal((await post({...form,submission:randomUUID()},'192.0.2.2')).status,202);
    } finally { db.close(); }
  } finally {
    await browser?.close();
    process.kill(-server.pid,'SIGTERM');
    await once(server,'exit');
    fs.rmSync(tmp,{recursive:true,force:true});
  }
};
