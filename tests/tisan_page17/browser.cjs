/* Frame proof for Figma "17 · Proposed states 3" (755:23687), approved 25 Nov 2026.
 * Renders the generated-site contact states (template app, next dev, /api/contact reply replaced)
 * and the Workspace build detail states (the real tisan.tsx via tisan_ui.cjs --browser-script)
 * at 1440 and 375. Asserts the visible words equal the frame word for word and compares pixels
 * with the frame screenshots in frames/. The Workspace comparison covers the "Tisan workspace"
 * frame only; the sidebar and mobile top bar are the existing shell.
 * `node tests/tisan_page17/browser.cjs <dir>` also writes each rendered screenshot to <dir>. */
const fs = require('node:fs');
const os = require('node:os');
const net = require('node:net');
const path = require('node:path');
const assert = require('node:assert/strict');
const { spawn, execFileSync } = require('node:child_process');
const { once } = require('node:events');
const { createRequire } = require('node:module');
const root = path.resolve(__dirname, '../..');
const template = path.join(root, 'agents/tisan/templates/next-site');
const req = createRequire(path.join(template, 'package.json'));
const { chromium } = require(process.env.TISAN_TEST_PLAYWRIGHT || req.resolve('playwright'));
const sharp = req('sharp');
const shots = process.argv[2];
// Literata, Atkinson Hyperlegible and Jost are not installed in the test browser, so text
// renders in a fallback face; layout, colour and spacing must still line up.
const LIMIT = 0.08;

const CONTACT = [
  ['755-23688', 1440, 'sent'], ['755-23703', 375, 'sent'],
  ['755-23718', 1440, 'failed'], ['755-23733', 375, 'failed'],
  ['755-23748', 1440, 'limited'], ['755-23763', 375, 'limited'],
];
const CONTACT_TEXT = {
  sent: ['Your message is sent', "Thank you. We'll reply as soon as we can."],
  failed: ["Your message wasn't sent", 'Please try again.', 'Name', 'Email', 'Message', 'Try again'],
  limited: ['Please wait a moment', 'Too many messages were sent from here. Try again in a few minutes.', 'Name', 'Email', 'Message', 'Send'],
};
const REPLY = { sent: [202, { ok: true }], failed: [503, { ok: false }], limited: [429, { ok: false }] };

// [1440 frame, 375 frame, Tank stage, staged URL, approved words]
const BUILDS = [
  ['755-23833', '755-23839', 'requested', null, ['Waiting for approval', "Building starts once it's approved."]],
  ['755-23900', '755-23906', 'queued', null, ['Queued', 'Your build starts soon.']],
  ['755-23967', '755-23973', 'build', null, ['Building', 'Your staging site is being built.']],
  ['755-24034', '755-24042', 'awaiting_promote', 'https://placeholder-stage.invalid/', ['Ready to review', 'Your staging site is ready.', 'Open staging site']],
  ['755-24105', '755-24111', 'blocked', null, ["This build didn't finish", 'Nothing was published. Your request is saved.']],
  ['755-24172', '755-24177', 'unavailable', null, ['Builds are unavailable. Please try again.']],
];
// The 375 frames start with the shell's "Menu" row; the workspace content starts 46px down.
const MOBILE_OFFSET = 46;

async function compare(id, shot, top = 0) {
  const frame = await sharp(path.join(__dirname, 'frames', id + '.png')).removeAlpha().raw().toBuffer({ resolveWithObject: true });
  const actual = await sharp(shot).removeAlpha().raw().toBuffer({ resolveWithObject: true });
  const width = Math.min(frame.info.width, actual.info.width);
  const rows = Math.min(frame.info.height - top, actual.info.height);
  let changed = 0;
  for (let y = 0; y < rows; y++) for (let x = 0; x < width; x++) {
    const a = ((y + top) * frame.info.width + x) * 3, b = (y * actual.info.width + x) * 3;
    if (Math.max(...[0, 1, 2].map(c => Math.abs(frame.data[a + c] - actual.data[b + c]))) > 32) changed++;
  }
  if (shots) fs.writeFileSync(path.join(shots, id + '.png'), shot);
  return changed / (width * rows);
}

const lines = text => text.split('\n').map(s => s.trim()).filter(Boolean);

async function contact(browser, report) {
  const listener = net.createServer(); listener.listen(0, '127.0.0.1'); await once(listener, 'listening');
  const port = listener.address().port; await new Promise(r => listener.close(r));
  const origin = 'http://127.0.0.1:' + port;
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'tisan-page17-'));
  const app = path.join(tmp, 'project');
  fs.cpSync(template, app, { recursive: true, filter: f => !['node_modules', '.next', 'test-results'].includes(path.basename(f)) });
  fs.symlinkSync(path.join(template, 'node_modules'), path.join(app, 'node_modules'), 'dir');
  const server = spawn(process.execPath, [req.resolve('next/dist/bin/next'), 'dev', '-H', '127.0.0.1', '-p', String(port)],
    { cwd: app, detached: true, stdio: 'ignore', env: { ...process.env, NEXT_TELEMETRY_DISABLED: '1' } });
  try {
    for (let i = 0; i < 300; i++) {
      try { if ((await fetch(origin + '/contact')).ok) break; } catch {}
      await new Promise(r => setTimeout(r, 200));
    }
    for (const [id, width, state] of CONTACT) {
      const height = (await sharp(path.join(__dirname, 'frames', id + '.png')).metadata()).height;
      const page = await browser.newPage({ viewport: { width, height } });
      const [status, body] = REPLY[state];
      await page.route('**/api/contact', r => r.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) }));
      await page.goto(origin + '/contact', { waitUntil: 'networkidle' });
      await page.addStyleTag({ content: 'nextjs-portal{display:none!important}' }); // next dev badge
      await page.getByLabel('Name', { exact: true }).fill('Visitor');
      await page.getByLabel('Email', { exact: true }).fill('visitor@example.invalid');
      await page.getByLabel('Message', { exact: true }).fill('My enquiry');
      await page.getByRole('button', { name: 'Send', exact: true }).click();
      await page.getByRole('heading', { level: 1, name: CONTACT_TEXT[state][0], exact: true }).waitFor();
      assert.deepEqual(lines(await page.getByRole('main').innerText()), CONTACT_TEXT[state], id);
      await page.evaluate(() => document.activeElement?.blur());
      await page.mouse.move(0, 0);
      const shot = await page.screenshot({ clip: { x: 0, y: 0, width, height } });
      report[id] = await compare(id, shot);
      await page.close();
    }
  } finally {
    process.kill(-server.pid, 'SIGTERM');
    await once(server, 'exit');
    fs.rmSync(tmp, { recursive: true, force: true });
  }
}

async function builds(browser, report) {
  const script = execFileSync(process.execPath, [path.join(root, 'tests/acceptance/tisan_ui.cjs'), '--browser-script'],
    { env: { ...process.env, TISAN_ACCEPTANCE_ROW: 'T01' }, maxBuffer: 64 << 20 }).toString();
  const css = fs.readFileSync(path.join(root, 'workspace/app/tisan/tisan.css'), 'utf8');
  const id = '00000000-0000-4000-a000-000000000001';
  for (const [wide, narrow, stage, url, words] of BUILDS) {
    for (const [frame, width] of [[wide, 1440], [narrow, 375]]) {
      const page = await browser.newPage({ viewport: { width, height: 900 } });
      await page.route('**/*', r => {
        const u = new URL(r.request().url());
        if (u.pathname.startsWith('/brand/')) return r.fulfill({ path: path.join(root, 'workspace/public/brand', path.basename(u.pathname)) });
        if (u.pathname === '/tisan') return r.fulfill({ contentType: 'text/html', body: '<div id="root"></div>' });
        return r.abort();
      });
      await page.goto('http://127.0.0.1/tisan?build=' + id);
      await page.evaluate(([stage, url, id]) => {
        window.realCommand = async () => stage === 'unavailable'
          ? { status: 200, data: { items: [], pages: [], available: false, more: false } }
          : { status: 200, data: { items: [{ id, name: 'placeholder site', brief: 'placeholder site', stage, canApprove: false, result: null, build: null, url }], pages: [], available: true, more: false } };
      }, [stage, url, id]);
      // next/font sets these in the Workspace layout; the fixture names the same families.
      await page.addStyleTag({ content: ':root{--font-inter:Inter;--font-jost:Jost}' + css });
      await page.addScriptTag({ content: script });
      const detail = page.locator('.build-state');
      await detail.getByText(words[0], { exact: true }).waitFor();
      assert.deepEqual(lines(await detail.innerText()), ['Tisan', 'Builds', ...words], frame);
      const box = await page.locator('.body').boundingBox();
      const top = width === 375 ? MOBILE_OFFSET : 0;
      const height = (await sharp(path.join(__dirname, 'frames', frame + '.png')).metadata()).height - top;
      const shot = await page.screenshot({ clip: { x: box.x, y: box.y, width: Math.min(box.width, 1220), height } });
      report[frame] = await compare(frame, shot, top);
      await page.close();
    }
  }
}

(async () => {
  if (shots) fs.mkdirSync(shots, { recursive: true });
  const browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] });
  const report = {};
  try {
    await contact(browser, report);
    await builds(browser, report);
  } finally { await browser.close(); }
  console.log(JSON.stringify(Object.fromEntries(Object.entries(report).map(([k, v]) => [k, +(v * 100).toFixed(2)]))));
  for (const [id, changed] of Object.entries(report)) assert(changed < LIMIT, `${id}: ${(changed * 100).toFixed(2)}% of pixels differ`);
  console.log('page 17 frames passed');
})().catch(e => { console.error(e); process.exitCode = 1; });
