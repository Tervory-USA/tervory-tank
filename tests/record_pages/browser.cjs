/* Offline Playwright proof for the approved record pages (Figma "16 · Proposed states 2").
 * Renders the production Tiger alert history and Radix findings/reports/private report
 * components at 1440 and 375 and compares each with its frame screenshot.
 * RECORD_PAGES_DATA=<json file> with RECORD_PAGES_VIEW=alerts|records|scan|report instead renders
 * real fromTiger()/records-model output and prints the visible text per row for the acceptance tests.
 * TIGER_TEST_TOOLS points to the pinned playwright/esbuild/pngjs prefix (tests/acceptance/tiger-browser). */
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const assert = require('node:assert/strict');
const root = path.resolve(__dirname, '../..');
const prefix = process.env.TIGER_TEST_TOOLS || path.join(root, 'tests/acceptance/tiger-browser/node_modules');
const { build } = require(path.join(prefix, 'esbuild'));
const { chromium } = require(path.join(prefix, 'playwright'));
const { PNG } = require(path.join(prefix, 'pngjs'));
const dataFile = process.env.RECORD_PAGES_DATA;
const output = path.join(root, '.tmp/record-pages');
fs.mkdirSync(output, { recursive: true });

// [frame, page, width, approved text in order]
const FRAMES = [
  ['751-9', 'alerts', 1440], ['751-45', 'alerts', 375],
  ['752-45', 'records', 1440], ['752-147', 'records', 375],
  ['752-76', 'scan', 1440], ['752-179', 'scan', 375],
  ['752-121', 'report', 1440], ['752-224', 'report', 375],
];
const TEXT = {
  alerts: ['Tiger', 'Alert history', ...['Price change', 'Stock change', 'New product', 'Below cost', 'Market gap']
    .flatMap(kind => [kind, 'Fieldlight desk lamp · North shop'])],
  records: ['Radix', 'Findings and Reports', 'Scans', 'Target', 'Completed', 'Radix · Scan results', 'Completed', 'Result', 'Report', 'Completed', 'Result'],
  records375: ['Radix', 'Findings and Reports', ...['Radix · Scan results', 'Report'].flatMap(type => [type, 'Completed', 'Target', 'Completed', 'Result'])],
  scan: ['Findings and Reports', 'Radix · Scan results', 'Completed', 'Scan ID', 'Target', 'Completed', 'Findings', 'Finding', 'Severity', 'Explanation', 'Remediation'],
  report: ['Findings and Reports', 'Report', 'Completed', 'Scan ID', 'Target', 'Completed', 'Findings', 'Finding', 'Severity', 'Explanation', 'Remediation'],
};

async function bundle() {
  const entry = `import React from 'react'; import {createRoot} from 'react-dom/client';
    import {AlertHistory} from './workspace/app/tiger/alert-history';
    import {fromTiger} from './workspace/app/tiger/model';
    import {RadixRecords, RadixReportView} from './workspace/app/radix/records-view';
    import {toRecord, toReport} from './workspace/app/radix/records-model';
    import * as frame from './tests/record_pages/fixture';
    const params = new URLSearchParams(location.search); const view = params.get('page');
    const live = window.__data;
    let element;
    if (live) {
      if (view === 'alerts') element = <AlertHistory rows={fromTiger(live.watches, live.observations, live.alerts, new Date(live.now)).alerts}/>;
      else if (view === 'records') element = <RadixRecords rows={live.records.map(toRecord).filter(Boolean)}/>;
      else element = <RadixReportView report={toReport(live.report)}/>;
    } else {
      element = view === 'alerts' ? <AlertHistory rows={frame.alerts}/> : view === 'records' ? <RadixRecords rows={frame.records}/>
        : <RadixReportView report={frame.reports[view]}/>;
    }
    createRoot(document.getElementById('root')).render(element);`;
  const result = await build({
    stdin: { contents: entry, resolveDir: root, sourcefile: 'record-pages.tsx', loader: 'tsx' },
    bundle: true, write: false, platform: 'browser', jsx: 'automatic', nodePaths: [path.join(root, 'workspace/node_modules')],
    define: { 'process.env.NODE_ENV': '"production"' },
  });
  return result.outputFiles[0].contents;
}

function compare(id, width, height, shot) {
  const reference = PNG.sync.read(fs.readFileSync(path.join(__dirname, 'frames', `${id}.png`)));
  const actual = PNG.sync.read(shot);
  assert.equal(reference.width, width);
  const rows = Math.min(height, reference.height, actual.height);
  const diff = new PNG({ width, height: rows });
  let changed = 0;
  for (let y = 0; y < rows; y++) for (let x = 0; x < width; x++) {
    const a = (y * width + x) * 4;
    const delta = Math.max(...[0, 1, 2].map(c => Math.abs(actual.data[a + c] - reference.data[a + c])));
    const bad = delta > 32;
    if (bad) changed++;
    diff.data[a] = bad ? 232 : actual.data[a]; diff.data[a + 1] = bad ? 0 : actual.data[a + 1];
    diff.data[a + 2] = bad ? 8 : actual.data[a + 2]; diff.data[a + 3] = 255;
  }
  fs.writeFileSync(path.join(output, `${id}-diff.png`), PNG.sync.write(diff));
  return changed / (width * rows);
}

async function main() {
  const code = await bundle();
  const data = dataFile ? fs.readFileSync(dataFile, 'utf8') : 'null';
  const css = ['app/globals.css', 'app/record-pages.css'].map(file => fs.readFileSync(path.join(root, 'workspace', file), 'utf8')).join('\n');
  const fonts = `@font-face{font-family:Inter;src:url('/fonts/Inter-latin.woff2');font-weight:100 900}html{--font-inter:Inter}`;
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://placeholder.invalid');
    if (url.pathname === '/bundle.js') { res.setHeader('content-type', 'text/javascript'); return res.end(code); }
    if (url.pathname === '/fonts/Inter-latin.woff2') { res.setHeader('content-type', 'font/woff2'); return res.end(fs.readFileSync(path.join(root, 'workspace/app/fonts/Inter-latin.woff2'))); }
    if (/^\/(brand|tiger\/alerts|radix)\/[a-z0-9.-]+\.(png|svg)$/.test(url.pathname)) {
      res.setHeader('content-type', url.pathname.endsWith('svg') ? 'image/svg+xml' : 'image/png');
      return res.end(fs.readFileSync(path.join(root, 'workspace/public', url.pathname)));
    }
    res.setHeader('content-type', 'text/html');
    res.end(`<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><style>${fonts}\n${css}</style></head><body><main id="shell-content"><div id="root"></div></main><script>window.__data=${data.replace(/</g, '\\u003c')}</script><script src="/bundle.js"></script></body></html>`);
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch({ headless: true, args: ['--no-sandbox', '--font-render-hinting=none', '--disable-lcd-text', '--force-color-profile=srgb'] });
  const results = [];
  try {
    // Data mode renders one page (RECORD_PAGES_VIEW) at both approved widths.
    const frames = dataFile ? FRAMES.filter(frame => frame[1] === process.env.RECORD_PAGES_VIEW) : FRAMES;
    assert.ok(frames.length > 0, 'unknown record page');
    for (const [id, view, width] of frames) {
      const reference = PNG.sync.read(fs.readFileSync(path.join(__dirname, 'frames', `${id}.png`)));
      const page = await browser.newPage({ viewport: { width, height: reference.height }, colorScheme: 'light' });
      const outside = [];
      await page.route('**/*', route => {
        if (route.request().url().startsWith(origin)) return route.continue();
        outside.push(route.request().url());
        return route.abort();
      });
      await page.goto(`${origin}/?page=${view}`, { waitUntil: 'domcontentloaded' });
      await page.locator('.rp-title').waitFor();
      await page.evaluate(() => document.fonts.ready);
      await page.waitForFunction(() => Array.from(document.images).every(image => image.complete));
      for (const image of await page.locator('img').all()) {
        const box = await image.evaluate(el => ({ src: el.getAttribute('src'), ok: el.complete && el.naturalWidth > 0, w: el.getBoundingClientRect().width, h: el.getBoundingClientRect().height }));
        assert.ok(box.ok, `${id}: ${box.src} did not load`);
        assert.deepEqual([box.w, box.h], box.src.includes('tervory-logo') ? [144, 26.390625] : [24, 24], `${id}: ${box.src} geometry`);
      }
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, `${id}: horizontal overflow`);
      if (dataFile) {
        const rows = await page.locator('.rp-alert, .rp-record').evaluateAll(els => els.map(el => ({
          kind: el.dataset.alertKind ?? el.dataset.recordKind, href: el.getAttribute('href'),
          text: Array.from(el.querySelectorAll('h2, p')).map(p => p.textContent) })));
        const report = view === 'scan' || view === 'report' ? await page.locator('.rp-main').evaluate(el => ({
          values: Array.from(el.querySelectorAll('.rp-value')).map(p => p.textContent),
          links: Array.from(el.querySelectorAll('a')).map(a => a.getAttribute('href')) })) : null;
        await page.screenshot({ path: path.join(output, `${view}-${width}-data.png`), fullPage: true });
        console.log('DATA ' + JSON.stringify({ view, width, rows, report }));
      } else {
        const text = (await page.locator('.rp').innerText()).split('\n').map(line => line.trim()).filter(Boolean);
        assert.deepEqual(text, TEXT[view + (view === 'records' && width === 375 ? '375' : '')], `${id}: visible text differs from the frame`);
        const shot = await page.screenshot({ path: path.join(output, `${id}.png`), fullPage: false });
        const ratio = compare(id, width, reference.height, shot);
        results.push({ id, width, changedRatio: ratio });
        console.log(`${id} changed pixels ${(ratio * 100).toFixed(2)}%`);
      }
      assert.deepEqual(outside, [], `${id}: requests left the page`);
      await page.close();
    }
    if (!dataFile) {
      fs.writeFileSync(path.join(output, 'results.json'), JSON.stringify(results, null, 2));
      for (const result of results) assert.ok(result.changedRatio < 0.02, `${result.id}: ${(result.changedRatio * 100).toFixed(2)}% differs`);
      console.log('record pages match the approved frames');
    }
  } finally {
    await browser.close();
    await new Promise(resolve => server.close(resolve));
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
