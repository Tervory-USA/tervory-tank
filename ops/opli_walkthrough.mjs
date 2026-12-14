// OPLI in the browser, recorded live on app.tervory.com/opli (14 Dec 2026).
// Signs in as one of Tervory's own @tervory.com test tenant admins (password from remote_setup's
// walkpasswords, never printed), connects GitHub with this run's own GITHUB_TOKEN (scoped to this
// repository), opens it in OPLI, asks for one small change, applies the proposed edit and publishes
// a pull request. Records a phone-size video and screenshots to --output. Prints steps only.
import fs from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {createRequire} from 'node:module';
import {parseArgs} from 'node:util';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
// Inputs are arguments (no new setting names): --email, --repo, --token-file (the run's own token).
const {values} = parseArgs({options: {output: {type: 'string', default: 'opli-walkthrough'}, email: {type: 'string', default: 'hello@tervory.com'},
  repo: {type: 'string', default: ''}, 'token-file': {type: 'string', default: ''}}});
const out = path.resolve(values.output);
await fs.mkdir(out, {recursive: true});
const APP = 'https://app.tervory.com';
const email = values.email.toLowerCase();
const password = JSON.parse(process.env.WALKTHROUGH_PASSWORDS || '{}')[email];
const token = values['token-file'] ? (await fs.readFile(values['token-file'], 'utf8')).trim() : '';
const repo = values.repo;
const ask = 'Create a new file docs/opli-web-check.md with one line: "OPLI web window check, 14 Dec 2026." Check first that it does not exist. Make only that edit.';
if (!password || !token || !repo) { console.log('Missing the test password, token or repository.'); process.exit(2); }
const require = createRequire(path.join(root, 'workspace/package.json'));
const {chromium} = require(process.env.LIVE_CHECK_PLAYWRIGHT_PATH || 'playwright');
const browser = await chromium.launch({headless: true});
const isSignIn = (url) => { const u = new URL(url); return u.hostname === 'auth.tervory.com' || u.pathname.startsWith('/sign-in'); };
const results = {steps: []};
const step = (text) => { console.log(text); results.steps.push(text); };

const context = await browser.newContext({viewport: {width: 390, height: 844}, deviceScaleFactor: 2, isMobile: true, hasTouch: true,
  recordVideo: {dir: out, size: {width: 390, height: 844}}});
const page = await context.newPage();
let n = 0;
const shot = async (name) => page.screenshot({path: path.join(out, `${String(++n).padStart(2, '0')}-${name}.png`)}).catch(() => {});
try {
  await page.goto(`${APP}/sign-in?callbackUrl=%2Fopli`, {waitUntil: 'load'});
  const button = page.getByRole('button', {name: /sign-in|sign in/i}).first();
  if (await button.isVisible().catch(() => false)) await button.click();
  await page.waitForLoadState('load');
  const login = page.locator('input[name="loginName"], #loginName, input[type="email"], input[autocomplete="username"]').first();
  await login.waitFor({state: 'visible', timeout: 20000});
  await page.waitForLoadState('networkidle').catch(() => {});
  // The hosted form hydrates after load; type until its Continue button enables.
  const submit = page.locator('#submit-button, button[type="submit"]').first();
  const enter = async (field, value) => {
    for (let attempt = 0; attempt < 5; attempt++) {
      await field.fill('');
      await field.pressSequentially(value, {delay: 30});
      if (await submit.isEnabled().catch(() => false)) break;
      await page.waitForTimeout(1500);
    }
    // The final submit can navigate away while Playwright still waits on the button.
    await submit.click({timeout: 8000}).catch(() => page.keyboard.press('Enter').catch(() => {}));
    await page.waitForLoadState('load').catch(() => {});
  };
  await enter(login, email);
  step('Sign-in name sent');
  const secret = page.locator('input[type="password"]').first();
  await secret.waitFor({state: 'visible', timeout: 20000});
  await page.waitForLoadState('networkidle').catch(() => {});
  await enter(secret, password);
  step('Sign-in password sent');
  for (let i = 0; i < 8 && isSignIn(page.url()); i++) {
    const skip = page.getByRole('button', {name: /^(skip|not now|later|continue)$/i});
    if (await skip.isVisible().catch(() => false)) await skip.click({timeout: 5000}).catch(() => {});
    await page.waitForTimeout(2500);
  }
  step(`Signed in: ${!isSignIn(page.url())} at ${new URL(page.url()).hostname}${new URL(page.url()).pathname}`);
  await shot('signed-in');
  if (!new URL(page.url()).pathname.startsWith('/opli')) await page.goto(`${APP}/opli`, {waitUntil: 'load'});
  step(`Page: ${new URL(page.url()).pathname} HTTP ok`);
  await page.getByText('Connect GitHub').waitFor({timeout: 30000});
  await shot('connect-github');
  const tokenField = page.locator('input[type="password"]');
  const save = page.getByRole('button', {name: 'Save'});
  for (let attempt = 0; attempt < 5 && !(await save.isEnabled().catch(() => false)); attempt++) {
    await tokenField.click();
    await tokenField.fill('');
    await tokenField.pressSequentially(token, {delay: 10});
    await page.waitForTimeout(800);
  }
  step(`Token typed: ${(await tokenField.inputValue().catch(() => '')).length} characters`);
  await save.click({timeout: 10000});
  const filter = page.getByPlaceholder('Filter, or type owner/repository');
  await filter.waitFor({timeout: 30000});
  step('GitHub connected');
  // The run's token belongs to an app installation, so type the repository instead of listing.
  await filter.click(); await filter.pressSequentially(repo, {delay: 20});
  await page.waitForTimeout(1500);
  await shot('choose-repository');
  await page.getByRole('button', {name: `Open ${repo}`}).click();
  await page.getByText(/What should change in/).waitFor({timeout: 60000});
  step(`Opened ${repo}`);
  await shot('repository-open');
  const box = page.getByPlaceholder('Ask OPLI to change something');
  for (let attempt = 0; attempt < 5 && !(await page.getByRole('button', {name: 'Send'}).isEnabled().catch(() => false)); attempt++) {
    await box.click(); await box.fill(''); await box.pressSequentially(ask, {delay: 5}); await page.waitForTimeout(800);
  }
  await shot('ask');
  await page.getByRole('button', {name: 'Send'}).click();
  const applied = page.getByRole('button', {name: 'Apply'}).first();
  const answer = page.locator('.opli-answer').first();
  const error = page.locator('.opli-error').first();
  const deadline = Date.now() + 8 * 60_000;
  let edited = false;
  while (Date.now() < deadline) {
    if (await applied.isVisible().catch(() => false)) {
      await shot('proposed-edit');
      await applied.click(); edited = true; step('Edit proposed and applied');
      break;
    }
    if (await error.isVisible().catch(() => false)) { step(`Error: ${(await error.innerText()).slice(0, 300)}`); break; }
    await page.waitForTimeout(2000);
  }
  if (edited) {
    await page.locator('.opli-busy').waitFor({state: 'detached', timeout: 6 * 60_000}).catch(() => {});
    await shot('after-edit');
    await page.getByRole('button', {name: 'Publish PR'}).click();
    const opened = page.getByRole('link', {name: 'Open PR'});
    await opened.waitFor({timeout: 120000}).catch(() => {});
    const pr = await opened.getAttribute('href').catch(() => null);
    step(`Pull request: ${pr ?? 'not opened'}`);
    results.pr = pr;
  }
  if (await answer.isVisible().catch(() => false)) step(`First answer: ${(await answer.innerText()).slice(0, 300).replace(/\s+/g, ' ')}`);
  const cost = await page.locator('.opli-cost').innerText().catch(() => '');
  step(`Session spend shown: ${cost}`);
  await page.waitForTimeout(2500);
  await shot('done');
} catch (error) {
  step(`Stopped: ${String(error?.message || error).split('\n')[0].slice(0, 300)}`);
  await shot('stopped');
} finally {
  await context.close();
  await browser.close();
  await fs.writeFile(path.join(out, 'results.json'), JSON.stringify(results, null, 2));
}
