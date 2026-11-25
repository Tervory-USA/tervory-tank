const fs = require('node:fs'), path = require('node:path'), http = require('node:http'), assert = require('node:assert/strict');
const root = path.resolve(__dirname, '..'), base = path.join(root, 'workspace');
const tools = process.env.WORKSPACE_BROWSER_TOOLS || process.env.TRIGGER_BROWSER_TOOLS || process.env.COMMAND_TEST_TOOLS || path.join(__dirname, 'browser/node_modules');
const {build} = require(path.join(tools, 'esbuild')), {chromium} = require(path.join(tools, 'playwright'));

(async () => {
  const bundle = await build({stdin: {contents: `import React from 'react';import {createRoot} from 'react-dom/client';import Tasks from './app/tasks/page';createRoot(document.getElementById('root')).render(<Tasks/>);`,
    resolveDir: base, loader: 'tsx'}, bundle: true, write: false, jsx: 'automatic', outfile: '/tmp/task-board.js', define: {'process.env.NODE_ENV': '"production"'}});
  const resources = new Map(bundle.outputFiles.map(file => ['/' + path.basename(file.path), file.contents]));
  const css = fs.readFileSync(path.join(base, 'app/globals.css'), 'utf8') + '\n' + new TextDecoder().decode(resources.get('/task-board.css'));
  const html = `<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><style>${css}</style></head><body><main id="root"></main><script src="/task-board.js"></script></body></html>`;
  const rows = Array.from({length: 120}, (_, index) => ({
    id: `20000000-0000-4000-8000-${String(index + 1).padStart(12, '0')}`, title: `Recorded task ${index + 1}`, task_type: 'tier0.answer',
    status: index % 2 ? 'unverified' : 'delivered', result: `Recorded result ${index + 1}`, error: null,
    ledger_id: `30000000-0000-4000-8000-${String(index + 1).padStart(12, '0')}`, created_at: '2026-11-01T00:00:00Z',
    cost_usd: index === 2 ? 0 : .1, cost_pending: index === 2, latency_ms: 10,
    feedback: null, feedback_kind: index === 0 ? 'wrong' : null, feedback_note: index === 0 ? 'Recorded correction note' : null,
  }));
  let release, gated = true, fail = false, calls = [], submissions = 0;
  const gate = new Promise(resolve => { release = resolve; });
  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, 'http://localhost');
    if (resources.has(url.pathname)) {res.setHeader('content-type', url.pathname.endsWith('.css') ? 'text/css' : 'text/javascript'); return res.end(resources.get(url.pathname));}
    if (url.pathname === '/api/workspace/tasks') {
      if (gated) await gate;
      res.setHeader('content-type', 'application/json');
      if (fail && url.searchParams.has('cursor')) {res.writeHead(503); return res.end('{}');}
      assert.equal(url.searchParams.get('limit'), '50'); assert(!url.searchParams.has('tenant_id'));
      const owned = req.headers['x-test-owner'] === 'empty' ? [] : rows;
      const start = Number(url.searchParams.get('cursor') ?? 0); calls.push(start);
      return res.end(JSON.stringify({tasks: owned.slice(start, start + 50), next_cursor: start + 50 < owned.length ? String(start + 50) : null}));
    }
    if (url.pathname === '/api/tasks' && req.method === 'POST') {
      submissions++; res.writeHead(503, {'content-type': 'application/json'});
      return res.end(JSON.stringify({error: 'Something went wrong'}));
    }
    if (url.pathname.startsWith('/brand/') || url.pathname.startsWith('/fonts/')) {res.writeHead(404); return res.end();}
    res.setHeader('content-type', 'text/html'); res.end(html);
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch({executablePath: process.env.READ1_CHROMIUM_EXECUTABLE || '/usr/bin/chromium', headless: true, args: ['--no-sandbox']});
  const errors = [], outside = [];
  try {
    const context = await browser.newContext({viewport: {width: 1440, height: 900}});
    await context.route('**/*', route => {
      if (!route.request().url().startsWith(origin + '/')) {outside.push(route.request().url()); return route.abort();}
      return route.continue();
    });
    const page = await context.newPage(); page.on('pageerror', error => errors.push(error.message));
    await page.goto(origin + '/tasks');
    await page.getByRole('status').filter({hasText: 'Loading…'}).waitFor();
    assert.equal(await page.getByText('No work yet', {exact: true}).count(), 0);
    gated = false; release();
    await page.waitForFunction(() => document.querySelectorAll('article.card').length === 120);
    assert.deepEqual(calls, [0, 50, 100]);
    assert.equal(await page.locator('.card.delivered').count(), 60); assert.equal(await page.locator('.card.unverified').count(), 60);
    await page.getByRole('heading', {name: 'Delivered 60', exact: true}).waitFor();
    await page.getByRole('heading', {name: 'Unverified 60', exact: true}).waitFor();
    await page.getByText('Recorded correction note', {exact: true}).waitFor();
    const last = page.getByText('Recorded result 120', {exact: true}); await last.scrollIntoViewIfNeeded(); assert(await last.isVisible());
    assert.equal(await page.locator('.card.unverified .fb').count(), 0); assert.equal(await page.locator('.card.delivered .fb').count(), 60);
    assert.equal(await page.locator('#task-20000000-0000-4000-8000-000000000003 dd').first().textContent(), '—');
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.setViewportSize({width: 375, height: 900});
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.getByLabel('Title', {exact: true}).fill(rows[119].title);
    await page.getByLabel('What you need', {exact: true}).fill('A new request with an older title');
    await page.getByRole('button', {name: 'Add task', exact: true}).click();
    await page.getByRole('status').filter({hasText: 'Do not submit it again'}).waitFor();
    fail = true;
    const failedPage = page.waitForResponse(response => response.url().includes('/api/workspace/tasks?') && response.url().includes('cursor=') && response.status() === 503);
    await page.getByRole('button', {name: 'Try again', exact: true}).click();
    await (await failedPage).finished();
    await page.getByRole('alert').filter({hasText: 'Something went wrong'}).waitFor();
    assert.equal(await page.locator('article.card').count(), 120, 'a failed later page must preserve the previous complete view');
    fail = false; await page.getByRole('button', {name: 'Try again', exact: true}).click();
    await page.getByRole('alert').waitFor({state: 'hidden'});
    assert(await page.getByRole('button', {name: 'Add task', exact: true}).isDisabled(), 'an older title cannot resolve an uncertain new submission');
    assert.equal(await page.getByLabel('Title', {exact: true}).inputValue(), rows[119].title);
    assert.equal(submissions, 1);
    fail = true; await page.reload();
    await page.getByRole('alert').filter({hasText: 'Something went wrong'}).waitFor();
    assert.equal(await page.getByText('No work yet', {exact: true}).count(), 0);
    assert.equal(await page.locator('article').count(), 0, 'a partial page must not appear to be the full board');
    fail = false; await page.getByRole('button', {name: 'Try again', exact: true}).click();
    await page.waitForFunction(() => document.querySelectorAll('article.card').length === 120);
    const empty = await browser.newContext({extraHTTPHeaders: {'x-test-owner': 'empty'}, viewport: {width: 375, height: 900}});
    const emptyPage = await empty.newPage(); await emptyPage.goto(origin + '/tasks');
    await emptyPage.getByText('No work yet', {exact: true}).waitFor();
    assert.equal(await emptyPage.locator('.task-empty h2').textContent(), 'No work yet');
    assert.equal(await emptyPage.locator('.task-empty p').textContent(), 'Queued · Running · Delivered · Unverified · Failed');
    assert.equal(await emptyPage.locator('.board').count(), 0);
    assert(await emptyPage.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await emptyPage.setViewportSize({width: 1440, height: 900});
    assert.equal(await emptyPage.locator('.task-empty p').textContent(), 'Queued · Running · Delivered · Unverified · Failed');
    assert(await emptyPage.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.equal(await emptyPage.locator('article').count(), 0);
    assert.equal(await emptyPage.getByText('Recorded correction note', {exact: true}).count(), 0);
    assert.deepEqual(errors, []); assert.deepEqual(outside, []);
    console.log('Task board browser passed: 120 paged results, Delivered/Unverified, recorded correction, unknown cost, approved loading/empty/error/retry, mobile and isolated empty view.');
  } finally {await browser.close(); server.closeAllConnections(); await new Promise(resolve => server.close(resolve));}
})().catch(error => {console.error(error); process.exitCode = 1;});
