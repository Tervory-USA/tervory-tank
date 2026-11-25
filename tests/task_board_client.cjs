const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), Module = require('node:module');
const root = path.resolve(__dirname, '..'), base = path.join(root, 'workspace');
const ts = require(path.join(base, 'node_modules/typescript'));
const resolve = Module._resolveFilename;
Module._resolveFilename = function(name, parent, ...rest) {
  return resolve.call(this, name.startsWith('@/') ? path.join(base, name.slice(2)) : name, parent, ...rest);
};
require.extensions['.ts'] = (m, f) => m._compile(ts.transpileModule(fs.readFileSync(f, 'utf8'),
  {compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022}}).outputText, f);
const identity = {tenantId: '10000000-0000-4000-8000-000000000001', userId: 'board-user'};
let denied = false, failure = null, calls = [], memoryCalls = [], memoryFailure = null;
class CommandRequestError extends Error { constructor(status) { super('unavailable'); this.status = status; } }
for (const [file, exports] of [
  ['lib/tenant.ts', {currentTenant: async () => { if (denied) throw new Error(); return identity; }}],
  ['lib/workspace-gates.ts', {listTasksWithMemory: async (tenant, user) => {
    memoryCalls.push({tenant, user}); if (memoryFailure) throw new CommandRequestError(memoryFailure); return [];
  }}],
  ['lib/tank.ts', {CommandRequestError, workspaceRequest: async (actor, target) => {
    calls.push({actor, target}); if (failure) throw new CommandRequestError(failure);
    return {results: [], tasks: [], next_cursor: null};
  }}],
]) {
  const filename = path.join(base, file);
  require.cache[filename] = {id: filename, filename, loaded: true, exports};
}

(async () => {
  delete process.env.WORKSPACE_MEMORY_ENABLED;
  for (const name of ['tasks', 'results']) {
    const {GET} = require(path.join(base, 'app/api/workspace', name, 'route.ts'));
    const response = await GET(new Request(`https://app.tervory.com/api/workspace/${name}?limit=200&cursor=older-page&tenant_id=foreign&user_id=foreign`));
    assert.equal(response.status, 200); assert.equal(response.headers.get('cache-control'), 'private, no-store');
    assert.deepEqual(calls.at(-1), {actor: identity, target: `/${name}?cursor=older-page&limit=200`});
    await GET(new Request(`https://app.tervory.com/api/workspace/${name}?cursor=${encodeURIComponent('&tenant_id=foreign')}`));
    const forwarded = new URL(calls.at(-1).target, 'https://tank.invalid');
    assert.deepEqual([...forwarded.searchParams.keys()], ['cursor']);
    assert.equal(forwarded.searchParams.get('cursor'), '&tenant_id=foreign');
    await GET(new Request(`https://app.tervory.com/api/workspace/${name}`));
    assert.equal(calls.at(-1).target, `/${name}`);
    for (failure of [403, 422, 502]) {
      const result = await GET(new Request(`https://app.tervory.com/api/workspace/${name}?limit=0`));
      assert.equal(result.status, failure); assert.equal((await result.json()).error, 'The results could not be read.');
    }
    failure = null; denied = true;
    const before = calls.length;
    assert.equal((await GET(new Request(`https://app.tervory.com/api/workspace/${name}`))).status, 502);
    assert.equal(calls.length, before); denied = false;
  }
  const tasksRoute = require(path.join(base, 'app/api/workspace/tasks/route.ts'));
  const resultsRoute = require(path.join(base, 'app/api/workspace/results/route.ts'));
  delete process.env.WORKSPACE_MEMORY_ENABLED;
  await tasksRoute.GET(new Request('https://app.tervory.com/api/workspace/tasks'));
  assert.deepEqual(memoryCalls, [], 'default-off reads must add no memory work');
  process.env.WORKSPACE_MEMORY_ENABLED = 'true';
  await tasksRoute.GET(new Request('https://app.tervory.com/api/workspace/tasks?tenant_id=foreign&user_id=foreign'));
  assert.deepEqual(memoryCalls, [{tenant: identity.tenantId, user: identity.userId}]);
  await tasksRoute.GET(new Request('https://app.tervory.com/api/workspace/tasks?cursor=older-page'));
  await resultsRoute.GET(new Request('https://app.tervory.com/api/workspace/results'));
  assert.equal(memoryCalls.length, 1, 'cursor/result reads must not repeat the checkpoint');
  memoryFailure = 403;
  const before = calls.length;
  assert.equal((await tasksRoute.GET(new Request('https://app.tervory.com/api/workspace/tasks'))).status, 403);
  assert.equal(calls.length, before + 1, 'read the board first, then refuse to expose it after a gate authorization failure');
  delete process.env.WORKSPACE_MEMORY_ENABLED; memoryFailure = null;
  const {readBoard} = require(path.join(base, 'app/tasks/board.ts'));
  const rows = Array.from({length: 120}, (_, index) => ({
    id: `task-${index}`, title: `Recorded task ${index}`, task_type: 'tier0.answer', status: index % 2 ? 'unverified' : 'delivered',
    result: `Recorded result ${index}`, error: null, ledger_id: `ledger-${index}`, created_at: '2026-11-01T00:00:00Z',
    cost_usd: null, cost_pending: true, latency_ms: null, feedback: null, feedback_kind: null, feedback_note: 'Recorded correction',
  }));
  calls = [];
  const board = await readBoard(async url => {
    const query = new URL(url, 'https://app.tervory.com').searchParams;
    assert.equal(query.get('limit'), '50'); assert(!query.has('tenant_id'));
    const start = Number(query.get('cursor') ?? 0); calls.push(start);
    return Response.json({tasks: rows.slice(start, start + 50), next_cursor: start + 50 < rows.length ? String(start + 50) : null});
  });
  assert.deepEqual(calls, [0, 50, 100]); assert.deepEqual(board, rows);
  assert.equal(new Set(board.map(row => row.id)).size, 120);
  let count = 0;
  await assert.rejects(readBoard(async () => ++count === 1 ? Response.json({tasks: rows.slice(0, 50), next_cursor: '50'}) : new Response(null, {status: 503})));
  assert.equal(count, 2);
  await assert.rejects(readBoard(async () => Response.json({tasks: [{...rows[0], status: 'done'}], next_cursor: null})));
  await assert.rejects(readBoard(async () => Response.json({tasks: [], next_cursor: 'repeat'})));
  await assert.rejects(readBoard(async () => Response.json({tasks: rows.slice(0, 1), next_cursor: 'repeat'})));
  assert.deepEqual(await readBoard(async () => Response.json({tasks: [], next_cursor: null})), []);
  console.log('Board and proxy contracts passed: all 120 rows, recorded states/notes, paging failure, cursor progress, identity and error propagation.');
})().catch(error => { console.error(error); process.exitCode = 1; });
