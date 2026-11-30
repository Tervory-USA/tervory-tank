// OPLI cloud session, offline: the real CLI agent loop and CodeFolder edit a real git
// repository. Tank's code turns and the session's worker endpoints are fakes. Only the
// hunks the owner accepts reach the files; a refused command never runs.
import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { codeSession } from '../../../cli/src/code-mode.mjs';
import { CodeFolder, splitDiff } from '../../../cli/src/code-tools.mjs';
import { editAsk, hunks, selectedDiff, steeredSession } from '../session.mjs';

const TWO_HUNKS = '--- a/file.txt\n+++ b/file.txt\n@@ -1 +1 @@\n-one\n+ONE\n@@ -5 +5 @@\n-five\n+FIVE\n';
const NUMBERS = 'one\ntwo\nthree\nfour\nfive\n';

test('hunks are split and selected exactly as the desktop panel does', () => {
  const files = splitDiff(TWO_HUNKS);
  assert.deepEqual(editAsk(files), [{ name: 'file.txt', hunks: [
    { index: 0, label: 'file.txt:1', diff: '-one\n+ONE' }, { index: 1, label: 'file.txt:5', diff: '-five\n+FIVE' }] }]);
  assert.equal(hunks(files[0]).length, 2);
  assert.equal(selectedDiff(files, new Set([1])), '--- a/file.txt\n+++ b/file.txt\n@@ -5,1 +5,1 @@\n-five\n+FIVE\n');
  assert.equal(selectedDiff(files, new Set()), '');
});

async function repository() {
  const root = await mkdtemp(join(tmpdir(), 'opli-session-'));
  execFileSync('git', ['init', '-q', root]);
  await writeFile(join(root, 'file.txt'), NUMBERS);
  return root;
}

function fakeTank(rounds) {
  const turns = [];
  return { turns, tank: { async json(path, body) {
    if (path === '/v1/command/threads') return { thread_id: 'session-thread' };
    assert.equal(path, '/v1/command/threads/session-thread/code-turn');
    assert.equal(body.model, 'auto');
    turns.push(body);
    const next = rounds.shift() ?? { answer: 'Done.', requests: [] };
    return { receipt: { rows: [] }, answer: '', ...next };
  } } };
}

function fakeWorker({ decisions, inputs }) {
  const asks = []; const calls = [];
  const post = async (path, body) => {
    calls.push(path);
    if (path === 'ask') { asks.push(body); return { ask_id: 'ask-' + asks.length }; }
    if (path === 'answer') { const decision = decisions.shift(); return decision ? { pending: false, ...decision } : { pending: true }; }
    if (path === 'input') { const input = inputs.shift(); return input ? { pending: false, ...input } : { pending: true }; }
    throw new Error('Unexpected worker path ' + path);
  };
  return { post, asks, calls };
}

test('only accepted hunks are applied; follow-up messages continue; publish ends the loop', async () => {
  const root = await repository();
  try {
    const { tank, turns } = fakeTank([
      { requests: [{ name: 'read_file', arguments: { path: 'file.txt' } }] },
      { requests: [{ name: 'propose_edit', arguments: { diff: TWO_HUNKS } }] },
      { answer: 'Applied what you accepted.', requests: [] },
      { answer: 'Second request answered.', requests: [] },
    ]);
    // The first answer is still pending once: the worker waits, it never assumes.
    const worker = fakeWorker({ decisions: [null, { accept: [1] }], inputs: [null, { kind: 'message', text: 'Now explain it' }, { kind: 'publish', text: 'Capitalise five' }] });
    const decisions = worker.post;
    let waited = 0;
    const steered = steeredSession({ job: { prompt: 'Capitalise the numbers' }, post: async (path, body) => {
      if (path === 'answer' && waited === 0) { waited++; return { pending: true }; }
      return decisions(path, body);
    }, splitDiff, CodeFolder, wait: async () => {}, pollMs: 0 });
    await codeSession(tank, root, 'auto', steered.io, () => [], value => value, { createFolder: steered.createFolder });
    assert.equal(await readFile(join(root, 'file.txt'), 'utf8'), 'one\ntwo\nthree\nfour\nFIVE\n');
    assert.equal(worker.asks.length, 1);
    assert.deepEqual(worker.asks[0], { kind: 'edit', files: [{ name: 'file.txt', hunks: [
      { index: 0, label: 'file.txt:1', diff: '-one\n+ONE' }, { index: 1, label: 'file.txt:5', diff: '-five\n+FIVE' }] }] });
    assert.match(turns[0].text, /^Capitalise the numbers\n/);
    assert(turns.some(turn => /^Now explain it\n/.test(turn.text ?? '')));
    assert.deepEqual(steered.state, { publish: true, first: false, title: 'Capitalise five' });
  } finally { await rm(root, { recursive: true, force: true }); }
});

test('a rejected edit writes nothing and a refused command never runs', async () => {
  const root = await repository();
  try {
    const marker = join(root, 'ran.txt');
    const { tank, turns } = fakeTank([
      { requests: [{ name: 'read_file', arguments: { path: 'file.txt' } }] },
      { requests: [{ name: 'propose_edit', arguments: { diff: TWO_HUNKS } }] },
    ]);
    const worker = fakeWorker({ decisions: [{ accept: [] }], inputs: [{ kind: 'message', text: 'Run the check' }, { kind: 'end', text: '' }] });
    const steered = steeredSession({ job: { prompt: 'Change it' }, post: worker.post, splitDiff, CodeFolder, wait: async () => {}, pollMs: 0 });
    await codeSession(tank, root, 'auto', steered.io, () => [], value => value, { createFolder: steered.createFolder });
    assert.equal(await readFile(join(root, 'file.txt'), 'utf8'), NUMBERS);
    // Declining stops that turn before another model call; the next message starts a new turn.
    assert.equal(turns.length, 3);
    assert.match(turns[2].text, /^Run the check\n/);

    const second = fakeTank([
      { requests: [{ name: 'run_command', arguments: { command: `touch ${marker}` } }] },
    ]);
    const refused = fakeWorker({ decisions: [{ approve: false }], inputs: [{ kind: 'end', text: '' }] });
    const steeredAgain = steeredSession({ job: { prompt: 'Run it' }, post: refused.post, splitDiff, CodeFolder, wait: async () => {}, pollMs: 0 });
    await codeSession(second.tank, root, 'auto', steeredAgain.io, () => [], value => value, { createFolder: steeredAgain.createFolder });
    assert.deepEqual(refused.asks, [{ kind: 'command', command: `touch ${marker}` }]);
    await assert.rejects(readFile(marker), { code: 'ENOENT' });
    assert.equal(steeredAgain.state.publish, false);
  } finally { await rm(root, { recursive: true, force: true }); }
});

test('cancelling the session while an answer is pending applies nothing', async () => {
  const root = await repository();
  try {
    const controller = new AbortController();
    const { tank } = fakeTank([
      { requests: [{ name: 'read_file', arguments: { path: 'file.txt' } }] },
      { requests: [{ name: 'propose_edit', arguments: { diff: TWO_HUNKS } }] },
    ]);
    const post = async path => {
      if (path === 'ask') return { ask_id: 'ask-1' };
      controller.abort();
      return { pending: true };
    };
    const steered = steeredSession({ job: { prompt: 'Change it' }, post, splitDiff, CodeFolder, signal: controller.signal, wait: async () => {}, pollMs: 0 });
    await codeSession(tank, root, 'auto', { ...steered.io, signal: controller.signal }, () => [], value => value, { createFolder: steered.createFolder }).catch(() => {});
    assert.equal(await readFile(join(root, 'file.txt'), 'utf8'), NUMBERS);
    assert.equal(steered.state.publish, false);
  } finally { await rm(root, { recursive: true, force: true }); }
});
