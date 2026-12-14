// Signed-in live journey for Zin.Zan private playback on app.tervory.com (Gate A, 14 Dec 2026).
// The demo store admin (OWNER) signs in, opens the store console on zinzan.tervory.com through
// Workspace, and the viewer (VIEWER, a user of the same tenant) watches through Workspace's
// account bridge. A user of another tenant (OUTSIDER) is refused. Passwords come from
// remote_setup.py walkpasswords (a file, masked, never printed). Prints ids, statuses and booleans only.
//   --phase prepare  upload the committed test clip, add one product moment, approve, publish with a
//                  60-minute access policy, then check the original upload plays for the viewer.
//   --phase watch  (after the server-owned private_mux_bindings row exists for PUBLICATION)
//                  check private HLS through Workspace with no provider URL, then revoke.
// Usage: --phase P --passwords FILE --owner EMAIL [--viewer EMAIL] [--outsider EMAIL]
//        [--clip FILE] [--video ID --publication ID]
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import fs from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {createRequire} from 'node:module';
import {parseArgs} from 'node:util';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const require = createRequire(path.join(root, 'workspace/package.json'));
const {chromium} = require(process.env.LIVE_CHECK_PLAYWRIGHT_PATH || 'playwright');
const N = 'https://app.tervory.com', W = 'https://zinzan.tervory.com', BASE = '/v1/zinzan/console/api/reviews';
const {values: args} = parseArgs({options: Object.fromEntries(['phase', 'passwords', 'owner', 'viewer', 'outsider', 'clip', 'video', 'publication']
  .map(name => [name, {type: 'string', default: ''}]))});
assert.ok(['prepare', 'watch'].includes(args.phase) && args.passwords && args.owner, 'usage');
const phase = args.phase, passwords = JSON.parse(await fs.readFile(args.passwords, 'utf8'));
const owner = args.owner.toLowerCase(), viewer = (args.viewer || owner).toLowerCase();
const outsider = (args.outsider || Object.keys(passwords).find(e => e !== owner && e !== viewer) || '').toLowerCase();
const isSignIn = (url) => { const u = new URL(url); return u.hostname === 'auth.tervory.com' || u.pathname.startsWith('/sign-in'); };
const log = (step, value) => console.log(JSON.stringify({step, ...value}));

async function signedIn(browser, email, options = {}) {
  const context = await browser.newContext({viewport: {width: 1280, height: 900}, serviceWorkers: 'block', ...options});
  context.setDefaultTimeout(30000);
  const page = await context.newPage();
  await page.goto(`${N}/sign-in?callbackUrl=%2Fzinzan`, {waitUntil: 'load'});
  const button = page.getByRole('button', {name: /sign-in|sign in/i}).first();
  if (await button.isVisible().catch(() => false)) await button.click();
  const login = page.locator('input[name="loginName"], #loginName, input[type="email"], input[autocomplete="username"]').first();
  await login.waitFor({state: 'visible', timeout: 20000});
  await login.fill(email);
  await page.locator('#submit-button, button[type="submit"]').first().click();
  const secret = page.locator('input[type="password"]').first();
  await secret.waitFor({state: 'visible', timeout: 20000});
  assert.ok(passwords[email], 'no password for a journey account');
  await secret.fill(passwords[email]);
  await page.locator('#submit-button, button[type="submit"]').first().click();
  for (let step = 0; step < 6 && isSignIn(page.url()); step++) {
    // Only an enabled prompt button (skip MFA setup and the like); the password page's own
    // submit is briefly disabled while it signs in, and clicking it would only wait.
    const skip = page.getByRole('button', {name: /^(skip|not now|later|continue)$/i}).first();
    if (await skip.isVisible().catch(() => false) && await skip.isEnabled().catch(() => false)) await skip.click({timeout: 5000}).catch(() => {});
    await page.waitForTimeout(3000);
  }
  if (isSignIn(page.url())) {
    const alert = (await page.locator('[role="alert"], .error, [data-testid="error"]').first().textContent().catch(() => '') || '').trim().slice(0, 120);
    throw new Error('sign-in did not finish at ' + new URL(page.url()).pathname + (alert ? ' (' + alert + ')' : ''));
  }
  return {context, page};
}

async function openConsole(browser) {
  const {context, page} = await signedIn(browser, owner);
  if (new URL(page.url()).pathname !== '/zinzan') await page.goto(`${N}/zinzan`, {waitUntil: 'load'});
  await page.evaluate(() => document.querySelector('form[action="/zinzan/console"]')?.removeAttribute('target'));
  const session = page.waitForResponse(r => new URL(r.url()).origin === W && new URL(r.url()).pathname === '/v1/zinzan/console/session');
  await page.getByRole('button', {name: 'Open store console', exact: true}).click();
  assert.equal((await session).status(), 200, 'console session');
  const api = async (method, suffix = '', data) => {
    const r = await context.request.fetch(W + BASE + suffix, {method, data, headers: {Origin: W}, timeout: 120000});
    let body = null; try { body = await r.json(); } catch {}
    return {status: r.status(), body};
  };
  return {context, page, api};
}

async function issue(api, video, publication) {
  const r = await api('POST', `/${video}/publications/${publication}/viewer-links`, {mode: 'account'});
  assert.equal(r.status, 200, 'viewer link');
  const url = new URL(r.body.url);
  assert.equal(url.origin, N, 'account link opens on Workspace');
  return {url: r.body.url, grant: url.hash.slice('#grant='.length)};
}

async function outsiderRefused(browser, grant) {
  if (!outsider) return 'no other tenant account';
  const {context} = await signedIn(browser, outsider);
  const r = await context.request.post(N + '/v1/zinzan/private-viewer/account-session', {data: {grant}, headers: {Origin: N}, maxRedirects: 0});
  await context.close();
  // A refusal can be 401/403 (Worker) or 404 (Workspace, for a tenant without the viewer route); a
  // 404 still proves nothing leaked, and the owner's own redemption below proves the route is there.
  assert.ok([401, 403, 404].includes(r.status()), 'other tenant must be refused, got ' + r.status());
  return r.status();
}

async function watch(browser, link, touch) {
  const {context, page} = await signedIn(browser, viewer, touch ? {viewport: {width: 390, height: 844}, hasTouch: true, isMobile: true} : {});
  const offOrigin = [];
  page.on('request', r => { const u = new URL(r.url()); if (/^https?:$/.test(u.protocol) && u.origin !== N && u.hostname !== 'auth.tervory.com') offOrigin.push(u.origin); });
  const redeemed = page.waitForResponse(r => new URL(r.url()).pathname === '/v1/zinzan/private-viewer/account-session' && r.request().method() === 'POST');
  const seen = [];
  page.on('response', r => { const u = new URL(r.url()); if (u.origin === N) seen.push(r.request().method() + ' ' + u.pathname + ' ' + r.status()); });
  page.on('console', m => { if (m.type() === 'error') seen.push('console: ' + m.text().slice(0, 200)); });
  await page.goto(link.url);
  const answer = await redeemed.catch(async error => {
    // Paths and statuses only: the grant sits in the URL hash, which is never logged.
    const shown = await page.evaluate(() => document.body?.innerText?.slice(0, 300)).catch(() => '');
    throw new Error(`no account redemption; page ${new URL(page.url()).pathname} shows ${JSON.stringify(shown)}; ` +
      `responses ${JSON.stringify(seen.slice(0, 30))} (${error.message.split('\n')[0]})`);
  });
  assert.equal(answer.status(), 200, 'account redemption');
  const replay = await context.request.post(N + '/v1/zinzan/private-viewer/account-session', {data: {grant: link.grant}, headers: {Origin: N}});
  assert.equal(replay.status(), 401, 'grant replay');
  const video = page.locator('video').first();
  await video.waitFor({state: 'attached', timeout: 30000});
  await page.waitForFunction(() => { const v = document.querySelector('video'); return v && v.readyState >= 1; }, null, {timeout: 30000});
  await video.evaluate(v => { v.muted = true; return v.play(); });
  await page.waitForFunction(() => document.querySelector('video').currentTime > 1, null, {timeout: 30000});
  const played = await video.evaluate(v => ({currentTime: v.currentTime, width: v.videoWidth, height: v.videoHeight}));
  return {context, page, played, offOrigin: [...new Set(offOrigin)]};
}

const results = {phase, owner_is_viewer: owner === viewer, outsider_checked: Boolean(outsider)};
const browser = await chromium.launch({headless: true});
try {
  const {context: ownerContext, api} = await openConsole(browser);
  log('console', {ok: true});
  let video = args.video, publication = args.publication;
  if (phase === 'prepare') {
    assert.ok(args.clip, '--clip');
    const clip = await fs.readFile(args.clip);
    results.clip_sha256 = crypto.createHash('sha256').update(clip).digest('hex');
    let r = await api('POST', '', {video_base64: clip.toString('base64'), rights_confirmed: true});
    assert.equal(r.status, 200, 'upload ' + r.status + ' ' + JSON.stringify(r.body));
    video = r.body.id;
    r = await api('GET', '');
    const product = Object.keys(r.body.catalogue || {})[0];
    assert.ok(product, 'the store catalogue has a product with a store link');
    r = await api('PUT', '/' + video, {revision: 1, moments: [{start: 1, end: 4, product_id: product, approved: true,
      keyframe: {t: 1, x: 0.3, y: 0.25, w: 0.3, h: 0.3}}]});
    assert.equal(r.status, 200, 'moment ' + JSON.stringify(r.body));
    const revision = r.body.revision;
    r = await api('POST', `/${video}/approve`, {revision});
    assert.equal(r.status, 200, 'approve ' + JSON.stringify(r.body));
    r = await api('POST', `/${video}/publish`, {revision, request_id: crypto.randomUUID()});
    assert.equal(r.status, 200, 'publish ' + JSON.stringify(r.body));
    publication = r.body.id;
    r = await api('PUT', `/${video}/publications/${publication}/access-policy`, {seconds: 3600, expected_expires_at: null});
    assert.equal(r.status, 200, 'access policy');
    Object.assign(results, {video, publication, revision, product, access_expires_at: r.body.expires_at});
    log('published', {video, publication, revision});
  }
  assert.ok(video && publication, 'VIDEO and PUBLICATION');
  const link = await issue(api, video, publication);
  results.outsider_status = await outsiderRefused(browser, link.grant);
  const unsigned = await ownerContext.request.get(W + '/v1/zinzan/private-viewer/library', {headers: {Origin: W}});
  results.unsigned_worker_library = unsigned.status();
  assert.equal(unsigned.status(), 401, 'the Worker refuses a request without the account bridge');
  for (const touch of [false, true]) {
    const run = touch ? await issue(api, video, publication) : link;
    const seen = await watch(browser, run, touch);
    const timeline = `/v1/zinzan/private-viewer/${video}/${publication}/timeline`, media = timeline.replace(/timeline$/, 'media');
    const t = await seen.context.request.get(N + timeline);
    assert.equal(t.status(), 200, 'timeline');
    const data = await t.json();
    assert.equal(data.media_url, N + media);
    const entry = {touch, played: seen.played, off_origin_requests: seen.offOrigin, media_format: data.private_media_format || 'original'};
    if (phase === 'prepare') {
      const r = await seen.context.request.get(N + media, {headers: {Range: 'bytes=0-1023'}});
      assert.equal(r.status(), 206, 'original range');
      entry.original_range = 206;
    } else {
      assert.equal(data.private_media_format, 'hls-v1', 'private HLS');
      const r = await seen.context.request.get(N + media);
      assert.equal(r.status(), 200);
      const manifest = await r.text();
      assert.match(manifest, /^#EXTM3U/);
      entry.provider_url_in_manifest = /stream\.mux\.com|token=/.test(manifest);
      assert.equal(entry.provider_url_in_manifest, false);
      const children = [...manifest.matchAll(/https:\/\/[^\s"]+\?resource=[^\s"]+/g)].map(m => m[0]);
      assert.ok(children.length && children.every(c => new URL(c).origin === N), 'renditions stay on Workspace');
      const child = await seen.context.request.get(children[0]);
      entry.rendition = child.status();
      assert.equal(child.status(), 200);
      const forged = await seen.context.request.get(N + media + '?resource=invalid');
      entry.forged_resource = forged.status();
      assert.equal(forged.status(), 403);
    }
    assert.deepEqual(seen.offOrigin, [], 'the viewer page only talks to Workspace');
    results[touch ? 'phone' : 'desktop'] = entry;
    log('watched', entry);
    if (phase === 'watch' && touch) {
      const r = await api('DELETE', `/${video}/publications/${publication}`);
      assert.equal(r.status, 200, 'revoke');
      const after = await seen.context.request.get(N + media);
      results.after_revoke = after.status();
      assert.equal(after.status(), 410, 'revoked publication');
    }
    await seen.context.close();
  }
  results.ok = true;
} catch (error) {
  results.ok = false;
  results.error = String(error.message || error).slice(0, 400);
  process.exitCode = 1;
} finally {
  await browser.close();
}
console.log(JSON.stringify({format: 'zinzan-private-live-journey/1', ...results}, null, 2));
