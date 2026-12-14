// OPLI phone app (native Android build), recorded end to end on an Android emulator (14 Dec 2026).
// Installs the APK, opens OPLI, starts Trigger sign-in and approves this phone's device code at
// auth.tervory.com as one of Tervory's own @tervory.com test tenant admins (password from
// remote_setup walkpasswords, never printed). Then connects GitHub with this run's own
// GITHUB_TOKEN (this repository only), opens the repository, asks for one small change, applies the
// proposed edit and publishes a pull request. The app's WebView is driven over Chrome DevTools (a
// debug build allows it); screenshots and a screen recording come from the emulator itself.
import {execFileSync, spawn} from 'node:child_process';
import fs from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {createRequire} from 'node:module';
import {parseArgs} from 'node:util';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const {values} = parseArgs({options: {apk: {type: 'string'}, 'app-id': {type: 'string', default: 'com.tervory.opli.unsigned'}, output: {type: 'string', default: 'opli-phone'},
  email: {type: 'string', default: 'hello@tervory.com'}, repo: {type: 'string', default: ''}, 'token-file': {type: 'string', default: ''}}});
const out = path.resolve(values.output);
await fs.mkdir(out, {recursive: true});
const email = values.email.toLowerCase();
const password = JSON.parse(process.env.WALKTHROUGH_PASSWORDS || '{}')[email];
const token = values['token-file'] ? (await fs.readFile(values['token-file'], 'utf8')).trim() : '';
const repo = values.repo;
const appId = values['app-id'];
const ask = 'Create a new file docs/opli-phone-check.md with one line: "OPLI phone app check, 14 Dec 2026." Check first that it does not exist. Make only that edit.';
if (!password || !token || !repo || !values.apk) { console.log('Missing the APK, test password, token or repository.'); process.exit(2); }
const require = createRequire(path.join(root, 'workspace/package.json'));
const {chromium, _android: android} = require(process.env.LIVE_CHECK_PLAYWRIGHT_PATH || 'playwright');

const adb = (...args) => execFileSync('adb', args, {encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe']});
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const results = {steps: []};
const step = text => { console.log(text); results.steps.push(text); };
let n = 0;
const shot = async name => {
  try { await fs.writeFile(path.join(out, `${String(++n).padStart(2, '0')}-${name}.png`), execFileSync('adb', ['exec-out', 'screencap', '-p'], {maxBuffer: 64 << 20})); } catch { /* keep going */ }
};
const launch = () => adb('shell', 'monkey', '-p', appId, '-c', 'android.intent.category.LAUNCHER', '1');

// Screen recording in segments (the emulator caps one recording at three minutes).
let recording = true;
const segments = [];
(async () => {
  for (let i = 1; recording && i <= 6; i++) {
    const file = `/sdcard/opli-${i}.mp4`;
    segments.push(file);
    await new Promise(resolve => spawn('adb', ['shell', 'screenrecord', '--time-limit', '175', '--size', '720x1600', file], {stdio: 'ignore'}).on('exit', resolve));
  }
})();

async function approve(code) {
  // A separate browser on the runner plays the person approving the phone at auth.tervory.com.
  const browser = await chromium.launch({headless: true});
  const page = await browser.newPage({viewport: {width: 390, height: 844}});
  try {
    await page.goto(`https://auth.tervory.com/device?user_code=${encodeURIComponent(code)}`, {waitUntil: 'load'});
    const submit = page.locator('#submit-button, button[type="submit"]').first();
    const enter = async (field, value) => {
      for (let attempt = 0; attempt < 5; attempt++) {
        await field.fill(''); await field.pressSequentially(value, {delay: 30});
        if (await submit.isEnabled().catch(() => false)) break;
        await page.waitForTimeout(1500);
      }
      await submit.click({timeout: 8000}).catch(() => page.keyboard.press('Enter').catch(() => {}));
      await page.waitForLoadState('load').catch(() => {});
    };
    const codeField = page.locator('input[name="userCode"], input[name="user_code"], #userCode').first();
    if (await codeField.isVisible({timeout: 3000}).catch(() => false)) { await enter(codeField, code); step('Device code entered on the approval page'); }
    const login = page.locator('input[name="loginName"], #loginName, input[type="email"], input[autocomplete="username"]').first();
    if (await login.isVisible({timeout: 15000}).catch(() => false)) {
      await page.waitForLoadState('networkidle').catch(() => {});
      await enter(login, email);
      const secret = page.locator('input[type="password"]').first();
      await secret.waitFor({state: 'visible', timeout: 20000});
      await page.waitForLoadState('networkidle').catch(() => {});
      await enter(secret, password);
      step('Signed in on the approval page');
    }
    for (let i = 0; i < 10; i++) {
      await page.waitForTimeout(2000);
      const allow = page.getByRole('button', {name: /^(allow|approve|authori[sz]e|confirm|yes|continue)/i}).first();
      if (await allow.isVisible().catch(() => false)) { await allow.click({timeout: 5000}).catch(() => {}); step('Pressed allow on the approval page'); await page.waitForTimeout(3000); break; }
      const skip = page.getByRole('button', {name: /^(skip|not now|later)$/i});
      if (await skip.isVisible().catch(() => false)) await skip.click({timeout: 5000}).catch(() => {});
    }
    await page.screenshot({path: path.join(out, 'approval-page.png')}).catch(() => {});
    step(`Approval page now says: ${(await page.locator('body').innerText().catch(() => '')).replace(/\s+/g, ' ').slice(0, 200)}`);
  } finally { await browser.close(); }
}

let browser;
try {
  for (let i = 0; i < 30; i++) { try { adb('shell', 'ping', '-c', '1', '-W', '2', 'app.tervory.com'); break; } catch { await sleep(3000); } }
  adb('install', '-r', values.apk);
  step('APK installed');
  launch();
  // Playwright's Android driver attaches to the app's WebView (a debug build allows it); plain
  // CDP to a WebView fails on browser-context calls.
  const [device] = await android.devices();
  if (!device) throw new Error('No emulator found.');
  browser = device;
  const webview = await device.webView({pkg: appId}, {timeout: 90000});
  const page = await webview.page();
  step(`OPLI opened (${new URL(page.url()).origin})`);
  await page.getByRole('button', {name: 'Trigger sign-in'}).waitFor({timeout: 60000});
  await shot('open');
  // The emulator's network can come up after the app: retry until Tank hands out a code.
  const codeNode = page.locator('.code');
  for (let attempt = 1; attempt <= 8; attempt++) {
    await page.getByRole('button', {name: 'Trigger sign-in'}).click({timeout: 10000}).catch(() => {});
    if (await codeNode.waitFor({timeout: 15000}).then(() => true, () => false)) break;
    const problem = await page.locator('.notice').first().innerText().catch(() => '');
    step(`Sign-in attempt ${attempt}: ${problem.replace(/\s+/g, ' ').slice(0, 160) || 'no code yet'}`);
    await sleep(10000);
  }
  await codeNode.waitFor({timeout: 15000});
  const code = (await codeNode.innerText()).trim();
  step(`Device code from Tank: ${code}`);
  await sleep(3000);
  launch();
  await sleep(1500);
  await shot('device-code');
  await approve(code);
  await page.getByText('Connect GitHub').waitFor({timeout: 120000});
  step('Signed in on the phone');
  await shot('connect-github');
  await page.locator('input[aria-label="GitHub token"]').fill(token);
  await page.getByRole('button', {name: 'Save'}).click();
  const filter = page.locator('input[aria-label="Repository"]');
  await filter.waitFor({timeout: 30000});
  step('GitHub connected');
  await filter.fill(repo);
  await page.getByRole('button', {name: `Open ${repo}`}).click();
  await page.getByText(/What should change in/).waitFor({timeout: 60000});
  step(`Opened ${repo}`);
  await shot('repository-open');
  await page.locator('textarea[aria-label="Message"]').fill(ask);
  await shot('ask');
  await page.getByRole('button', {name: 'Send'}).click();
  const deadline = Date.now() + 8 * 60_000;
  let edited = false;
  while (Date.now() < deadline) {
    const apply = page.getByRole('button', {name: 'Apply'}).first();
    if (await apply.isVisible().catch(() => false)) {
      await apply.scrollIntoViewIfNeeded().catch(() => {});
      await shot('proposed-edit');
      await apply.click(); edited = true; step('Edit proposed and applied');
      break;
    }
    const failed = page.locator('.messages .failed[role="alert"]').last();
    if (await failed.isVisible().catch(() => false)) { step(`Error: ${(await failed.innerText()).slice(0, 300)}`); break; }
    await sleep(2000);
  }
  if (edited) {
    await page.getByRole('button', {name: 'Send'}).waitFor({timeout: 6 * 60_000}).catch(() => {});
    await shot('after-edit');
    await page.getByRole('button', {name: 'Publish PR'}).click();
    await page.getByRole('button', {name: 'Open PR'}).waitFor({timeout: 120000}).catch(() => {});
    const pr = await page.evaluate(() => JSON.parse(localStorage.getItem('opli.phone.session.v1') || '{}').prUrl || null).catch(() => null);
    step(`Pull request: ${pr ?? 'not opened'}`);
    results.pr = pr;
  }
  const answer = await page.locator('.messages .opli').first().innerText().catch(() => '');
  if (answer) step(`First answer: ${answer.slice(0, 300).replace(/\s+/g, ' ')}`);
  await sleep(2500);
  await shot('done');
} catch (error) {
  step(`Stopped: ${String(error?.message || error).split('\n')[0].slice(0, 300)}`);
  await shot('stopped');
} finally {
  recording = false;
  try { adb('shell', 'pkill', '-INT', 'screenrecord'); } catch { /* none running */ }
  await sleep(3000);
  for (const [i, file] of segments.entries()) { try { adb('pull', file, path.join(out, `phone-${i + 1}.mp4`)); } catch { /* not written */ } }
  await browser?.close().catch(() => {});
  await fs.writeFile(path.join(out, 'results.json'), JSON.stringify(results, null, 2));
}
