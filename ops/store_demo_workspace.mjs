// Rig set-up for the demo store through app.tervory.com itself (14 Dec 2026).
// Signs in as the demo store's admin (accounts@tervory.com, a Tervory test tenant that forwards
// to the founder; password from remote_setup.py walkpasswords, never printed), then calls the
// Workspace's own Rig admin route (/rig/admin/api, the one the Rig > Connect a feed screen uses):
// store settings, price rule, mapping, confirm, import of ops/store-demo/custom-nation-archon.json,
// fit approvals and an embed key for https://customnation.co.za. The Workspace sends the calls on
// to Tank with its own Access and Tank credentials. Prints statuses, counts and the publishable
// key (a shop key that ships in page HTML, not a secret).
import fs from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {createRequire} from 'node:module';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const APP = 'https://app.tervory.com';
const EMAIL = 'accounts@tervory.com';
const SITE = 'https://customnation.co.za';
const password = JSON.parse(process.env.WALKTHROUGH_PASSWORDS || '{}')[EMAIL];
if (!password) throw new Error('no password for the demo store admin');
const catalogue = await fs.readFile(path.join(root, 'ops/store-demo/custom-nation-archon.json'), 'utf8');
const require = createRequire(path.join(root, 'workspace/package.json'));
const {chromium} = require(process.env.LIVE_CHECK_PLAYWRIGHT_PATH || 'playwright');
const browser = await chromium.launch({headless: true});
const context = await browser.newContext({viewport: {width: 1280, height: 900}, serviceWorkers: 'block'});
context.setDefaultTimeout(30000);
const page = await context.newPage();
const isSignIn = (url) => { const u = new URL(url); return u.hostname === 'auth.tervory.com' || u.pathname.startsWith('/sign-in'); };

await page.goto(`${APP}/sign-in?callbackUrl=%2Frig%2Fadmin`, {waitUntil: 'load'});
const button = page.getByRole('button', {name: /sign-in|sign in/i}).first();
if (await button.isVisible().catch(() => false)) await button.click();
await page.waitForLoadState('load');
const login = page.locator('input[name="loginName"], #loginName, input[type="email"], input[autocomplete="username"]').first();
await login.waitFor({state: 'visible', timeout: 20000});
await login.fill(EMAIL);
await page.locator('#submit-button, button[type="submit"]').first().click();
const secret = page.locator('input[type="password"]').first();
await secret.waitFor({state: 'visible', timeout: 20000});
await secret.fill(password);
await page.locator('#submit-button, button[type="submit"]').first().click();
for (let step = 0; step < 6 && isSignIn(page.url()); step++) {
  const skip = page.getByRole('button', {name: /^(skip|not now|later|continue)$/i});
  if (await skip.isVisible().catch(() => false)) await skip.click({timeout: 3000}).catch(() => {});
  await page.waitForTimeout(3000);
}
if (isSignIn(page.url())) throw new Error('sign-in did not finish');
await page.goto(`${APP}/rig/admin`, {waitUntil: 'load'});
console.log('signed in; Rig admin page:', new URL(page.url()).pathname);

const call = (operation, data) => page.evaluate(async ([operation, data]) => {
  const reply = await fetch('/rig/admin/api', {method: 'POST', headers: {'content-type': 'application/json'},
    body: JSON.stringify({operation, data}), cache: 'no-store'});
  let body = null;
  try { body = await reply.json(); } catch {}
  return {status: reply.status, body};
}, [operation, data]);
const show = (label, r) => console.log(label, r.status, JSON.stringify({ok: r.body?.ok, message: r.body?.message,
  products: r.body?.panel?.products, fits: r.body?.panel?.fits?.length}).slice(0, 400));

let failed = false;
const step = async (label, operation, data) => {
  const r = await call(operation, data);
  show(label, r);
  if (r.status !== 200 || r.body?.ok === false) { failed = true; throw new Error(label + ' failed'); }
  return r.body;
};
try {
  await step('settings', 'settings', {name: 'Custom Nation', email: EMAIL, theme: 'custom-nation'});
  await step('price rule', 'price-rule', {margin_percent: '0', shop_currency: 'ZAR'});
  const feed = {distributor: 'catalogue', site: SITE, format: 'json', records_path: 'products', currency: 'ZAR',
    country: 'ZA', price_basis: 'selling', source: 'ftp_export', contents: catalogue, encoding: 'text'};
  const mapped = await step('mapping', 'mapping', feed);
  const columns = {...(mapped.mapping?.columns || {}), url: 'product_url'};
  await step('confirm mapping', 'confirm-mapping', {...feed, columns, preview_id: mapped.mapping?.preview_id});
  const imported = await step('import', 'import', {...feed, columns});
  let approved = 0;
  const fits = imported.panel?.fits || [];
  for (const fit of fits) {
    const r = await call('approve', {part_sku: fit.part_sku, fits_sku: fit.fits_sku, fits_family: fit.fits_family});
    approved += r.status === 200 && r.body?.ok !== false;
  }
  console.log(`fits approved: ${approved} of ${fits.length}`);
  const key = await step('embed key', 'embed-keys', {origins: [SITE]});
  console.log(`RIG_PUBLIC_KEY for ${SITE}: ${key.embed?.publishable_key || ''}`);
} catch (error) {
  failed = true;
  console.log('stopped:', String(error.message || error).slice(0, 300));
  await page.screenshot({path: path.join(process.env.RUNNER_TEMP || '/tmp', 'store-demo-error.png'), fullPage: true}).catch(() => {});
}
await browser.close();
process.exit(failed ? 1 : 0);
