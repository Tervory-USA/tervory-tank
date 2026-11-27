import { run } from '../src/client.mjs';
import { fakeToken } from './fixtures/bench-tank.mjs';
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { randomUUID } from 'node:crypto';
import { exchange } from '../src/exchange.mjs';

const file = fileURLToPath(new URL('../../tests/fixtures/data-exchange/job_input.csv', import.meta.url));

for (const answer of ['n', 'y']) {
  test('import honours the explicit answer ' + answer, async () => {
    const source = await readFile(file);
    const id = randomUUID(), version = randomUUID(), events = [];
    const tank = { async json(path, body) {
      const action = path.split('/').pop();
      events.push(action);
      if (action === 'imports') return { id };
      if (action === id) return { kind:'contacts', format:'csv', size:source.length, state:'uploading' };
      if (action === 'chunks') assert.deepEqual(Buffer.from(body.contents, 'base64'), source);
      if (action === 'preview') return { version };
      if (action === 'confirm') assert.equal(body.version, version);
      return {};
    } };
    await exchange(['import','contacts',file], tank, {
      write() {}, interactive:true, prompt: async () => answer,
    });
    assert.deepEqual(events, ['imports',id,'chunks','preview',...(answer === 'y' ? ['confirm'] : [])]);
  });
}

test('export passes filters and streams the binary body', async () => {
  const source = await readFile(file);
  const written = [];
  await exchange(['export','products','--format','xlsx','--filter','{}'], {
    async request(path, body) {
      assert.equal(path, '/v1/command/exchange/exports/products');
      assert.deepEqual(body, { format:'xlsx', filters:{} });
      return new Response(source);
    },
  }, { writeBytes: async chunk => written.push(chunk) });
  assert.deepEqual(Buffer.concat(written), source);
});

test('the CLI dispatches assistant history and exchange files to their own Tank endpoints', async () => {
  const calls = [];
  const io = { write() {} };
  const transport = async (url, request) => {
    calls.push([request.method, new URL(url).pathname]);
    return new Response(null, { status: 403 });
  };
  const store = { get: fakeToken };
  const id = '00000000-0000-4000-8000-000000000001';
  for (const [args, method, path] of [
    [['import', file], 'POST', 'imports/upload'],
    [['import', '--source', 'chatgpt', file], 'POST', 'imports/upload'],
    [['import', 'status'], 'GET', 'imports/status'],
    [['import', 'delete', id], 'DELETE', 'imports/' + id],
    [['import', 'contacts', file], 'POST', 'exchange/imports'],
    [['import', '--format', 'csv', 'contacts', file], 'POST', 'exchange/imports'],
    [['export', 'contacts'], 'POST', 'exchange/exports/contacts'],
  ]) {
    await assert.rejects(run(args, { store, transport, io }), { status: 403 });
    assert.deepEqual(calls.splice(0), [[method, '/v1/command/' + path]]);
  }
});
