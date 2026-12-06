import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { execFileSync } from 'node:child_process';
import { run, quoteText } from '../src/client.mjs';

const token = 'tv1.us-east.' + '1'.repeat(32) + '.' + ('placeholder' + 'x'.repeat(43)).slice(0, 43);
const quote = { rung: 2, tokens_in_estimate: 5000, tokens_out_limit: 1000, cost_usd_estimate: 0.0213, price_status: 'priced', files: ['file.txt'] };

async function repo(t) {
  const root = await mkdtemp(join(tmpdir(), 'opli-gate-cli-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  execFileSync('git', ['init', '-q', root]);
  await writeFile(join(root, 'file.txt'), 'old\n');
  return root;
}

// One code session through the real client: the first turn answers with the preflight given.
async function session(t, preflight, answers) {
  const root = await repo(t); const calls = []; let shown = ''; const labels = []; const queue = ['change file.txt', ...answers, '/exit'];
  await run(['code', root], { store: { get: async () => token }, io: {
    interactive: true, write: text => { shown += text; }, prompt: async label => { labels.push(label); return queue.shift() ?? '/exit'; },
  }, transport: async (url, init = {}) => {
    const path = new URL(url).pathname; const body = init.body ? JSON.parse(init.body) : undefined;
    calls.push({ path, body });
    if (path.endsWith('/threads')) return Response.json({ thread_id: 'thread' });
    if (path.includes('/paid-steps/approvals/')) return Response.json({ ok: true });
    const turns = calls.filter(call => call.path.endsWith('/code-turn')).length;
    return Response.json(turns === 1 && preflight ? { answer: '', requests: [], preflight } : { answer: 'Done', requests: [] });
  } });
  return { calls, shown, labels, turns: calls.filter(call => call.path.endsWith('/code-turn')) };
}

test('code mode shows a held quote; only a literal y approves it with Tank, then the prompt is resent', async t => {
  const waiting = { status: 'awaiting_approval', approval_id: 'approval-1', quote };
  const yes = await session(t, waiting, ['y']);
  assert(yes.shown.includes('Cost quote · waiting for approval\nRung 2 · about 5000 tokens in, up to 1000 out\nEstimated cost: $0.0213\nFiles\nfile.txt\nThis paid step needs approval before the model call.\n'));
  assert(yes.labels.includes('Approve [y/N] '));
  assert.deepEqual(yes.calls.find(call => call.path.includes('/paid-steps/approvals/')), { path: '/v1/command/paid-steps/approvals/approval-1', body: { approve: true, reason: 'Approved in OPLI' } });
  assert.equal(yes.turns.length, 2);
  assert.equal(yes.turns[1].body.continuation, true);
  assert.notEqual(yes.turns[1].body.request_id, yes.turns[0].body.request_id);
  for (const answer of ['n', 'yes', '']) {
    const no = await session(t, waiting, [answer]);
    assert.deepEqual(no.calls.find(call => call.path.includes('/paid-steps/approvals/')).body, { approve: false, reason: 'Declined in OPLI' });
    assert.equal(no.turns.length, 1, 'a declined quote makes no paid call');
    assert(no.shown.includes('Stopped before the model call\nRung 2'));
    assert(no.shown.includes('The paid step was declined.\n'));
  }
});

test('code mode shows Tank stops in plain words and keeps its own recent history', async t => {
  const held = await session(t, { status: 'repeated_error' }, []);
  assert(held.shown.includes('Stopped before the model call\nThe same local error happened three times, so Tank stopped before paying again.\n'));
  assert.equal(held.turns.length, 1);
  assert(!held.calls.some(call => call.path === '/v1/command/threads/thread'), 'no extra thread read after a turn');
  const plain = await session(t, null, []);
  assert(!plain.shown.includes('Cost quote') && !plain.shown.includes('Stopped before'));
  assert.deepEqual(plain.turns[0].body.history, []);
  assert.equal(plain.turns[0].body.progress.build_stage, 0);
});

test('quote lines redact and neutralise Tank text; an unknown price says so', () => {
  const text = quoteText({ status: 'budget', reason: 'Stop \u001b[31mred\u001b[0m', task: 1, tasks: 3,
    quote: { ...quote, cost_usd_estimate: null, price_status: 'unpriced', files: ['ghp_' + 'C'.repeat(24)] } }, true);
  assert(text.startsWith('Stopped before the model call\nTask 1 of 3\nRung 2'));
  assert(text.includes('Estimated cost: unpriced\n'));
  assert(!text.includes('ghp_') && !text.includes('\u001b'));
});
