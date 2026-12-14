// Signed-in client walkthrough on app.tervory.com for Tervory's own test tenants (14 Dec 2026).
// For each person in WALKTHROUGH_PEOPLE ("email=product,product;..."), signs in through the hosted
// sign-in with the password in WALKTHROUGH_PASSWORDS (JSON {email: password}, from remote_setup's
// test_password, never printed), opens /onboarding/client, confirms the organisation, switches the
// listed products on with the terms accepted, and reads back the catalogue Tank answers. Writes
// results.json and a screenshot per step to --output. Prints headings, product states and HTTP
// statuses only.
import fs from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {createRequire} from 'node:module';
import {parseArgs} from 'node:util';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const {values} = parseArgs({options: {output: {type: 'string', default: 'client-walkthrough'}}});
const out = path.resolve(values.output);
await fs.mkdir(out, {recursive: true});
const APP = 'https://app.tervory.com';
const passwords = JSON.parse(process.env.WALKTHROUGH_PASSWORDS || '{}');
const people = (process.env.WALKTHROUGH_PEOPLE || '').split(';').map(s => s.trim()).filter(Boolean).map(entry => {
  const [email, list = ''] = entry.split('=');
  return {email: email.trim().toLowerCase(), products: list.split(',').map(s => s.trim()).filter(Boolean)};
});
const require = createRequire(path.join(root, 'workspace/package.json'));
const {chromium} = require(process.env.LIVE_CHECK_PLAYWRIGHT_PATH || 'playwright');
const browser = await chromium.launch({headless: true});
const results = [];
const isSignIn = (url) => {
  const u = new URL(url);
  return u.hostname === 'auth.tervory.com' || u.pathname.startsWith('/sign-in');
};

async function shot(page, name) {
  await page.screenshot({path: path.join(out, `${name}.png`), fullPage: true}).catch(() => {});
}

async function signIn(page, email, password, label) {
  await page.goto(`${APP}/sign-in?callbackUrl=%2Fonboarding%2Fclient`, {waitUntil: 'load'});
  const button = page.getByRole('button', {name: /sign-in|sign in/i}).first();
  if (await button.isVisible().catch(() => false)) await button.click();
  await page.waitForLoadState('load');
  const login = page.locator('input[name="loginName"], #loginName, input[type="email"], input[autocomplete="username"]').first();
  await login.waitFor({state: 'visible', timeout: 20000});
  await login.fill(email);
  await page.locator('#submit-button, button[type="submit"]').first().click();
  const secret = page.locator('input[type="password"]').first();
  await secret.waitFor({state: 'visible', timeout: 20000});
  await secret.fill(password);
  await page.locator('#submit-button, button[type="submit"]').first().click();
  for (let step = 0; step < 6 && isSignIn(page.url()); step++) {
    const skip = page.getByRole('button', {name: /^(skip|not now|later|continue)$/i});
    if (await skip.isVisible().catch(() => false)) await skip.click();
    await page.waitForTimeout(3000);
  }
  await shot(page, `${label}-signed-in`);
  return !isSignIn(page.url());
}

async function post(page, step, body) {
  return page.evaluate(async ([step, body]) => {
    const reply = await fetch('/api/workspace/signon/' + step, {method: 'POST', headers: {'content-type': 'application/json'},
      body: JSON.stringify(body)});
    let key = null;
    try { key = (await reply.json())?.key ?? null; } catch {}
    return {status: reply.status, key};
  }, [step, body]);
}

async function catalogue(page) {
  return page.evaluate(async () => {
    const reply = await fetch('/api/workspace/signon/products', {cache: 'no-store'});
    let body = null;
    try { body = await reply.json(); } catch {}
    return {status: reply.status, body};
  });
}

const heading = async (page) => (await page.locator('h1').first().textContent().catch(() => '') || '').trim();

let failed = 0;
for (const [index, person] of people.entries()) {
  const label = `person-${index + 1}`;
  const result = {person: label, products_wanted: person.products, steps: []};
  const context = await browser.newContext({viewport: {width: 1280, height: 900}, serviceWorkers: 'block'});
  context.setDefaultTimeout(30000);
  const page = await context.newPage();
  try {
    const secretFor = passwords[person.email];
    if (!secretFor) throw new Error('no password for this person');
    if (!(await signIn(page, person.email, secretFor, label))) throw new Error('sign-in did not finish at ' + new URL(page.url()).pathname);
    result.steps.push({step: 'signed-in', path: new URL(page.url()).pathname});
    if (!new URL(page.url()).pathname.startsWith('/onboarding/client')) {
      await page.goto(`${APP}/onboarding/client`, {waitUntil: 'load'});
    }
    result.steps.push({step: 'onboarding', path: new URL(page.url()).pathname, heading: await heading(page)});
    await shot(page, `${label}-onboarding`);
    let state = await catalogue(page);
    result.steps.push({step: 'catalogue-before', status: state.status, current: state.body?.current,
      terms_version: state.body?.terms_version, active: (state.body?.products || []).filter(p => p.active).map(p => p.agent)});
    if (state.body?.current === 'organisation') {
      const answer = await post(page, 'organisation', {});
      state = await catalogue(page);
      result.steps.push({step: 'organisation', ...answer, current: state.body?.current});
      await page.reload({waitUntil: 'load'});
    }
    if (state.body?.current === 'products' && person.products.length) {
      for (const product of person.products) {
        const box = page.locator(`input[name="product"][value="${product}"]`);
        if (!(await box.isChecked())) await box.check();
      }
      await page.locator('input[name="terms"]').check();
      await page.getByRole('button', {name: /^continue$/i}).click();
      await page.waitForTimeout(4000);
      const alert = (await page.locator('[role="alert"]').first().textContent().catch(() => '') || '').trim();
      state = await catalogue(page);
      result.steps.push({step: 'products', alert, current: state.body?.current});
      if (state.body?.current === 'products') {
        const answer = await post(page, 'products', {products: person.products, accepted: true, terms_version: state.body.terms_version});
        state = await catalogue(page);
        result.steps.push({step: 'products-direct', ...answer, current: state.body?.current});
      }
    }
    await shot(page, `${label}-after`);
    const active = (state.body?.products || []).filter(p => p.active).map(p => p.agent).sort();
    result.active = active;
    result.heading = await heading(page);
    result.ok = person.products.every(p => active.includes(p));
  } catch (error) {
    result.ok = false;
    result.error = String(error.message || error).slice(0, 300);
    await shot(page, `${label}-error`);
  }
  failed += !result.ok;
  results.push(result);
  console.log(JSON.stringify(result));
  await context.close();
}
await browser.close();
await fs.writeFile(path.join(out, 'results.json'), JSON.stringify(results, null, 2) + '\n');
process.exit(failed ? 1 : 0);
