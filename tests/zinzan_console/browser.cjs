/* Frame proof for the Zin.Zan console, Figma page 20 frame E (766:9), approved 25 Nov 2026.
 * Renders the real views (workspace/app/zinzan/views.tsx with model.ts, no-reply.tsx and
 * zinzan.css over the Workspace globals.css and fonts) at 1440 and 375 for every console frame:
 *   Orders 770:739 / 770:1035 (content 776:891 / 776:1315)
 *   Order detail · no reply 770:882 / 770:1117 (content 776:1103 / 776:1407)
 *   Dot analytics 770:954 / 770:1167 (content 776:1257 / 776:1480)
 * Asserts the visible words equal the frame word for word (data slots filled with the
 * frame's own bracket text), runs axe, checks the controls, and compares pixels with the
 * content-frame screenshots in frames/. The 1440 comparison covers the content area beside
 * the Workspace menu (1200 px, as drawn); the menu and the 375 menu bar are the existing shell.
 * The props here exist only in this test; no screen carries sample data.
 * `node tests/zinzan_console/browser.cjs <dir>` also writes each rendered screenshot to <dir>. */
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '../..');
const base = path.join(root, 'workspace');
const tools = process.env.WORKSPACE_BROWSER_TOOLS || path.join(root, 'tests/browser/node_modules');
const { build } = require(path.join(tools, 'esbuild'));
const { chromium } = require(path.join(tools, 'playwright'));
const shots = process.argv[2];
// Same tolerance as the page 17 proof: pixels whose channels differ by more than 32.
const LIMIT = 0.08;

const ID = n => `00000000-0000-4000-8000-00000000000${n}`;
// tank/ffl_transfers.py transfer_out (PR #882) shape, with the frame's bracket text as values.
const person = { name: '[Buyer name]', state: 'KS', email: '[Email]', phone: '[Phone]', home_address: '[Home address]' };
const dealer = { name: '[Dealer name]', premises: { street: '[Premises address]' }, licence_number: '[licence number]' };
const row = (n, status, licence_check, extra = {}) => ({
  id: ID(n), order_reference: '[Order no.]', status, channel: 'email', created_at: '2026-11-20T15:04:00Z',
  reply_by: '2026-11-22T15:04:00Z', buyer: person, dealer, check_state_law: false, state_check: { state: '[state]' },
  licence_check, licence_matched_on: '2026-11-20T15:00:00Z', ...extra,
});
const ORDERS = { no_reply_hours: 48, transfers: [
  row(1, 'requested', 'matched'),
  row(2, 'accepted', 'ezcheck_confirmed', { check_state_law: true }),
  row(3, 'declined', 'ezcheck_confirmed'),
  row(4, 'no_reply', 'not_on_record'),
] };
const DETAIL = row(5, 'no_reply', 'matched', { order_reference: '[order no.]', check_state_law: true });
const ZERO = { views: 0, dots_shown: 0, taps: 0, adds_to_cart: 0, checkouts: 0, orders: 0, first_tap_to_order_ms: null };
const ANALYTICS = { by: 'video', totals: ZERO, rows: [] };

const metrics = ['Views', 'Dots shown', 'Taps', 'Adds to cart', 'Checkouts', 'Orders', 'First tap to order'];
const WORDS = {
  orders1440: ['Orders', 'Orders', 'Dot analytics', 'Open store console',
    'Videos, regulated-brand add-ons and dot analytics for your store. Opens in a new tab.', 'Dealer no-reply time: 48 hours', 'Change',
    "Matched our records: the licence number is on our copy of ATF's FFL list.",
    "Confirmed in FFL eZ Check: you checked it in ATF's FFL eZ Check.",
    'Order', 'Buyer', 'Dealer', 'Licence check', 'Transfer', 'Sent',
    '[Order no.]', '[Buyer name]', '[Dealer name]', 'Matched our records', 'Request sent', '20 Nov 2026',
    '[Order no.]', 'Check state law', '[Buyer name]', '[Dealer name]', 'Confirmed in FFL eZ Check', 'Dealer accepted', '20 Nov 2026',
    '[Order no.]', '[Buyer name]', '[Dealer name]', 'Confirmed in FFL eZ Check', 'Dealer declined', '20 Nov 2026', 'Resend',
    '[Order no.]', '[Buyer name]', '[Dealer name]', 'Not on our records', 'No reply after 48 hours', '20 Nov 2026', 'Resend'],
  orders375: ['Orders', 'Orders', 'Dot analytics', 'Open store console',
    'Videos, regulated-brand add-ons and dot analytics for your store. Opens in a new tab.', 'Dealer no-reply time: 48 hours', 'Change',
    "Matched our records: the licence number is on our copy of ATF's FFL list.",
    "Confirmed in FFL eZ Check: you checked it in ATF's FFL eZ Check.",
    '[Order no.]', 'Request sent', '[Buyer name] · [Dealer name]', 'Matched our records', '20 Nov 2026',
    '[Order no.]', 'Dealer accepted', 'Check state law', '[Buyer name] · [Dealer name]', 'Confirmed in FFL eZ Check', '20 Nov 2026',
    '[Order no.]', 'Dealer declined', '[Buyer name] · [Dealer name]', 'Confirmed in FFL eZ Check', '20 Nov 2026', 'Resend',
    '[Order no.]', 'No reply after 48 hours', '[Buyer name] · [Dealer name]', 'Not on our records', '20 Nov 2026', 'Resend'],
  detail: ['Orders', 'Dot analytics', 'Orders', 'Order [order no.]', 'No reply after 48 hours', 'Check state law',
    'State law', 'Check state law',
    "This item needs state registration in [state], or [state]'s rule for it isn't on our records yet. Check the law before you ship.",
    'Licence check', 'Matched our records', "The licence number matched our copy of ATF's FFL list on 20 Nov 2026.",
    'Not yet confirmed in FFL eZ Check.', 'Open FFL eZ Check', 'I checked it in FFL eZ Check',
    'Transfer request', 'Request sent', '20 Nov 2026, 15:04', 'No reply after 48 hours', '22 Nov 2026, 15:04', 'Resend request',
    'Buyer', '[Buyer name]', '[Email]', '[Phone]', '[Home address]', 'Dealer', '[Dealer name]', '[Premises address]', 'FFL [licence number]'],
  analytics1440: ['Dot analytics', 'Orders', 'Dot analytics', 'By video', 'By product',
    ...metrics.flatMap(m => [m, m === 'First tap to order' ? 'No data' : '0']), 'Video', ...metrics, 'No data'],
  analytics375: ['Dot analytics', 'Orders', 'Dot analytics', 'By video', 'By product',
    ...metrics.flatMap(m => [m, m === 'First tap to order' ? 'No data' : '0']), 'No data'],
};

// [view, data, 1440 content frame, 375 content frame, words at 1440, words at 375]
const FRAMES = [
  ['orders', ORDERS, '776-891', '776-1315', WORDS.orders1440, WORDS.orders375],
  ['detail', DETAIL, '776-1103', '776-1407', WORDS.detail, WORDS.detail],
  ['analytics', ANALYTICS, '776-1257', '776-1480', WORDS.analytics1440, WORDS.analytics375],
];

const ENTRY = `
import React from 'react';
import { createRoot } from 'react-dom/client';
import { OrdersView, OrderDetailView, AnalyticsView } from './app/zinzan/views';
const { view, data, by } = window.FIXTURE;
const record = name => async form => { window.calls.push([name, Object.fromEntries(form.entries())]); };
const actions = { confirm: record('confirm'), resend: record('resend'), saveHours: record('saveHours') };
const element = view === 'orders' ? <OrdersView page={data} actions={actions} />
  : view === 'detail' ? <OrderDetailView transfer={data} actions={actions} />
  : <AnalyticsView data={data} by={by || 'video'} />;
createRoot(document.getElementById('root')).render(element);
`;
// next/link needs the App Router; in this standalone render it is a plain anchor with the same props.
const LINK = `import React from 'react'; export default function Link({ href, ...rest }) { return React.createElement('a', { href, ...rest }); }`;

async function bundle() {
  const result = await build({
    stdin: { contents: ENTRY, resolveDir: base, loader: 'tsx' }, bundle: true, write: false, jsx: 'automatic',
    outfile: '/tmp/zinzan-console.js', define: { 'process.env.NODE_ENV': '"production"' },
    plugins: [{ name: 'link', setup(b) {
      b.onResolve({ filter: /^next\/link$/ }, () => ({ path: 'next-link', namespace: 'shim' }));
      b.onLoad({ filter: /.*/, namespace: 'shim' }, () => ({ contents: LINK, loader: 'js', resolveDir: base }));
    } }],
  });
  return new Map(result.outputFiles.map(file => ['/' + path.basename(file.path), file.contents]));
}

function serve(resources) {
  const fonts = `@font-face{font-family:Inter;src:url(/fonts/Inter-latin.woff2) format("woff2");font-weight:100 900}
    @font-face{font-family:Jost;src:url(/fonts/Jost-300-latin.woff2) format("woff2");font-weight:300}
    :root{--font-inter:Inter;--font-jost:Jost}`;
  const css = fonts + fs.readFileSync(path.join(base, 'app/globals.css'), 'utf8') + '\n'
    + fs.readFileSync(path.join(base, 'app/zinzan/zinzan.css'), 'utf8');
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://localhost');
    if (resources.has(url.pathname)) { res.setHeader('content-type', 'text/javascript'); return res.end(resources.get(url.pathname)); }
    if (url.pathname.startsWith('/zinzan/') && url.pathname.endsWith('.svg')) {
      const file = path.join(base, 'public/zinzan', path.basename(url.pathname));
      if (fs.existsSync(file)) { res.setHeader('content-type', 'image/svg+xml'); return res.end(fs.readFileSync(file)); }
    }
    if (url.pathname.startsWith('/fonts/')) {
      res.setHeader('content-type', 'font/woff2');
      return res.end(fs.readFileSync(path.join(base, 'app/fonts', path.basename(url.pathname))));
    }
    if (url.pathname === '/frames') {
      res.setHeader('content-type', 'image/png');
      return res.end(fs.readFileSync(path.join(__dirname, 'frames', path.basename(url.searchParams.get('id')) + '.png')));
    }
    if (url.pathname === '/axe.js') { res.setHeader('content-type', 'text/javascript'); return res.end(fs.readFileSync(path.join(tools, 'axe-core/axe.min.js'))); }
    res.setHeader('content-type', 'text/html');
    res.end(`<!doctype html><html lang="en"><head><meta name="viewport" content="width=device-width,initial-scale=1"><title>Zin.Zan</title><style>${css}
      body{background:#f4f6fa} #stage{width:var(--stage)}</style></head>
      <body><div class="app-shell product"><div id="stage"><div id="root"></div></div></div><script src="/zinzan-console.js"></script></body></html>`);
  });
  return new Promise(resolve => server.listen(0, '127.0.0.1', () => resolve(server)));
}

/** Share of pixels that differ from the frame (transparent frame pixels sit on the page canvas). */
async function compare(page, id, shot) {
  return page.evaluate(async ([id, png]) => {
    const load = src => new Promise((ok, fail) => { const i = new Image(); i.onload = () => ok(i); i.onerror = fail; i.src = src; });
    const [frame, actual] = await Promise.all([load('/frames?id=' + id), load('data:image/png;base64,' + png)]);
    const width = Math.min(frame.width, actual.width), height = Math.min(frame.height, actual.height);
    const pixels = image => {
      const canvas = document.createElement('canvas'); canvas.width = width; canvas.height = height;
      const ctx = canvas.getContext('2d'); ctx.fillStyle = '#f4f6fa'; ctx.fillRect(0, 0, width, height); ctx.drawImage(image, 0, 0);
      return ctx.getImageData(0, 0, width, height).data;
    };
    const a = pixels(frame), b = pixels(actual);
    let changed = 0;
    for (let i = 0; i < a.length; i += 4) {
      if (Math.max(Math.abs(a[i] - b[i]), Math.abs(a[i + 1] - b[i + 1]), Math.abs(a[i + 2] - b[i + 2])) > 32) changed++;
    }
    return changed / (width * height);
  }, [id, shot.toString('base64')]);
}

const lines = text => text.split(/[\n\t]/).map(s => s.trim()).filter(Boolean);

async function open(browser, origin, width, view, data, by) {
  const page = await browser.newPage({ viewport: { width, height: 900 } });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', route => route.request().url().startsWith(origin + '/') ? route.continue() : route.abort());
  await page.addInitScript(([view, data, by, width]) => {
    window.FIXTURE = { view, data, by }; window.calls = [];
    document.addEventListener('DOMContentLoaded', () => document.documentElement.style.setProperty('--stage', width === 1440 ? '1200px' : '375px'));
  }, [view, data, by, width]);
  await page.goto(origin + '/zinzan');
  await page.locator('.zz').waitFor();
  await page.evaluate(() => document.fonts.ready);
  await page.waitForFunction(() => [...document.images].every(i => i.complete && i.naturalWidth > 0));
  return { page, errors };
}

async function axe(page, label) {
  await page.addScriptTag({ url: '/axe.js' });
  const result = await page.evaluate(() => window.axe.run(document.getElementById('root')));
  assert.deepEqual(result.violations.map(v => `${v.id}: ${v.nodes.map(n => n.target.join(' ')).join(', ')}`), [], label);
}

(async () => {
  if (shots) fs.mkdirSync(shots, { recursive: true });
  const server = await serve(await bundle());
  const origin = `http://127.0.0.1:${server.address().port}`;
  const executablePath = [process.env.READ1_CHROMIUM_EXECUTABLE, '/usr/bin/chromium'].find(p => p && fs.existsSync(p));
  const report = {};
  let browser;
  try {
    browser = await chromium.launch({ headless: true, args: ['--no-sandbox'], ...(executablePath ? { executablePath } : {}) });
    for (const [view, data, wide, narrow, words1440, words375] of FRAMES) {
      for (const [frame, width, words] of [[wide, 1440, words1440], [narrow, 375, words375]]) {
        const { page, errors } = await open(browser, origin, width, view, data);
        assert.deepEqual(lines(await page.locator('.zz').innerText()), words, `${frame} words`);
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${frame} scrolls sideways`);
        await axe(page, frame);
        const shot = await page.locator('.zz').screenshot();
        if (shots) fs.writeFileSync(path.join(shots, frame + '.png'), shot);
        report[frame] = await compare(page, frame, shot);
        assert.deepEqual(errors, [], frame);
        await page.close();
      }
    }

    // Logos and icons are the Figma files, at their drawn sizes.
    for (const width of [1440, 375]) {
      const { page } = await open(browser, origin, width, 'orders', ORDERS);
      const icons = await page.locator('.zz-icon:visible').evaluateAll(list => list.map(i => [new URL(i.src).pathname, i.getBoundingClientRect().width, i.getBoundingClientRect().height]));
      for (const [src, w, h] of icons) assert.equal(w, h, src);
      assert.deepEqual([...new Set(icons.map(i => i[0]))].sort(), ['/zinzan/flag.svg', '/zinzan/licence-ezcheck.svg', '/zinzan/licence-none.svg', '/zinzan/licence-records.svg', '/zinzan/resend.svg']);

      // Section tabs, the detail link, Resend and the dealer no-reply time.
      assert.equal(await page.getByRole('link', { name: 'Orders', exact: true }).getAttribute('aria-current'), 'page');
      assert.equal(await page.getByRole('link', { name: 'Dot analytics', exact: true }).getAttribute('href'), '/zinzan/analytics');
      assert.equal(await page.getByRole('link', { name: '[Order no.]', exact: true }).first().getAttribute('href'), `/zinzan/orders/${ID(1)}`);
      await page.getByRole('button', { name: 'Resend', exact: true }).first().click();
      await page.getByRole('button', { name: 'Change', exact: true }).click();
      const field = page.getByRole('spinbutton', { name: 'Dealer no-reply time: 48 hours', exact: true });
      await field.fill('72');
      await field.press('Enter');
      await page.getByRole('button', { name: 'Change', exact: true }).waitFor();
      assert.deepEqual(await page.evaluate(() => window.calls), [['resend', { id: ID(3) }], ['saveHours', { hours: '72' }]]);
      await page.close();
    }

    // Order detail: Open FFL eZ Check goes to ATF; the confirm and resend actions carry the order.
    {
      const { page } = await open(browser, origin, 1440, 'detail', DETAIL);
      const ez = page.getByRole('link', { name: 'Open FFL eZ Check', exact: true });
      assert.equal(await ez.getAttribute('href'), 'https://fflezcheck.atf.gov');
      assert.equal(await ez.getAttribute('target'), '_blank');
      assert.equal(await page.getByRole('link', { name: 'Orders', exact: true }).last().getAttribute('href'), '/zinzan');
      await page.getByRole('button', { name: 'I checked it in FFL eZ Check', exact: true }).click();
      await page.getByRole('button', { name: 'Resend request', exact: true }).click();
      await page.waitForFunction(() => window.calls.length === 2);
      assert.deepEqual(await page.evaluate(() => window.calls), [['confirm', { id: ID(5) }], ['resend', { id: ID(5) }]]);
      await page.close();
    }

    // Order detail states that the frame implies: confirmed in eZ Check (no pending line or
    // actions), accepted (no resend), no state-law flag (no section, no flag), and only the
    // buyer and dealer lines Tank holds (#882 stores no buyer home address).
    {
      const done = { ...DETAIL, status: 'accepted', licence_check: 'ezcheck_confirmed', check_state_law: false,
        buyer: { name: '[Buyer name]', state: 'KS', email: '[Email]', phone: null }, dealer: { ...dealer, premises: null } };
      const { page } = await open(browser, origin, 375, 'detail', done);
      assert.deepEqual(lines(await page.locator('.zz').innerText()), ['Orders', 'Dot analytics', 'Orders', 'Order [order no.]', 'Dealer accepted',
        'Licence check', 'Confirmed in FFL eZ Check', 'Transfer request', 'Request sent', '20 Nov 2026, 15:04',
        'Buyer', '[Buyer name]', '[Email]', 'Dealer', '[Dealer name]', 'FFL [licence number]']);
      await axe(page, 'detail accepted');
      await page.close();
    }

    // Dot analytics: By product, with totals, and Tank unavailable (every value No data, never 0).
    {
      const rows = [{ key: 'SKU-1', ...ZERO, views: 0, dots_shown: 4, taps: 2, adds_to_cart: 1 }];
      const totals = { ...ZERO, views: 1234, dots_shown: 4, taps: 2, adds_to_cart: 1 };
      const { page } = await open(browser, origin, 1440, 'analytics', { by: 'product', totals, rows }, 'product');
      assert.equal(await page.getByRole('link', { name: 'By product', exact: true }).getAttribute('aria-current'), 'page');
      assert.equal(await page.getByRole('link', { name: 'By video', exact: true }).getAttribute('href'), '/zinzan/analytics');
      assert.deepEqual(lines(await page.locator('.zz-tiles').innerText()),
        ['Views', '1,234', 'Dots shown', '4', 'Taps', '2', 'Adds to cart', '1', 'Checkouts', '0', 'Orders', '0', 'First tap to order', 'No data']);
      assert.deepEqual((await page.locator('.zz-analytics tbody tr').allInnerTexts()).map(t => t.split('\t').map(s => s.trim())),
        [['SKU-1', '0', '4', '2', '1', '0', '0', 'No data']]);
      assert.equal(await page.locator('.zz-empty').count(), 0);
      await axe(page, 'analytics by product');
      await page.close();
      for (const width of [1440, 375]) {
        const down = await open(browser, origin, width, 'analytics', null);
        assert.deepEqual(lines(await down.page.locator('.zz-tiles').innerText()), metrics.flatMap(m => [m, 'No data']));
        assert.equal(await down.page.locator('.zz-empty').innerText(), 'No data');
        await down.page.close();
      }
    }
  } finally {
    await browser?.close();
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
  }
  for (const [frame, share] of Object.entries(report)) console.log(`${frame}: ${(share * 100).toFixed(2)}% of pixels differ`);
  const over = Object.entries(report).filter(([, share]) => share > LIMIT);
  assert.deepEqual(over, [], `frames over ${LIMIT * 100}%`);
  console.log('Zin.Zan console frame proof passed for 6 frames at 1440 and 375.');
})().catch(error => { console.error(error); process.exitCode = 1; });
