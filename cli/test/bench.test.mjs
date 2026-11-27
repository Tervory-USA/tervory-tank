import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { chmod, mkdir, mkdtemp, readdir, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { CodeFolder } from '../src/code-tools.mjs';
import { BenchError, NOT_REPORTED, loadLock, runBenchmark, settingsFrom, summaryTable, tankTransport } from '../bench/bench.mjs';
import { answer, fakeToken, makeDiff, solver, startFakeTank } from './fixtures/bench-tank.mjs';

// Tank puts /usr/bin first for its CLI suite. Only this test process needs the
// standalone python3 prepared for scoring inside Seatbelt.
if (process.platform === 'darwin' && process.env.OPLI_BENCH_TEST_PYTHON_BIN) {
  process.env.PATH = `${process.env.OPLI_BENCH_TEST_PYTHON_BIN}:${process.env.PATH}`;
}

const work = await realpath(await mkdtemp(join(tmpdir(), 'bench-test-')));
test.after(() => rm(work, { recursive: true, force: true }));
const sha = text => createHash('sha256').update(text).digest('hex');
const git = (cwd, ...args) => execFileSync('git', ['-c', 'user.name=t', '-c', 'user.email=t@invalid', '-c', 'commit.gpgsign=false', ...args], { cwd }).toString().trim();

// Two Exercism-shaped tasks whose own unittest files decide pass or fail.
const EXERCISES = {
  adder: { stub: 'def add(a, b):\n    pass\n', good: 'def add(a, b):\n    return a + b\n', fn: 'add', cases: [[2, 3, 5], [-1, 1, 0]] },
  subber: { stub: 'def sub(a, b):\n    pass\n', good: 'def sub(a, b):\n    return a - b\n', fn: 'sub', cases: [[5, 3, 2], [0, 4, -4]] },
};
const testFile = (name, { fn, cases }) => `import unittest\n\nfrom ${name} import ${fn}\n\n\nclass T(unittest.TestCase):\n`
  + cases.map(([a, b, c], i) => `    def test_${i}(self):\n        self.assertEqual(${fn}(${a}, ${b}), ${c})\n`).join('\n');

async function fixture({ tamper } = {}) {
  const root = await mkdtemp(join(work, 'source-'));
  const repo = join(root, 'repo'); await mkdir(repo); git(repo, 'init', '-q');
  git(repo, 'config', 'uploadpack.allowAnySHA1InWant', 'true');
  const tasks = [];
  for (const [name, exercise] of Object.entries(EXERCISES)) {
    const dir = `practice/${name}`;
    const files = { '.docs/instructions.md': `Implement ${exercise.fn}.\n`, [`${name}.py`]: exercise.stub, [`${name}_test.py`]: testFile(name, exercise),
      '.meta/example.py': exercise.good };
    for (const [file, text] of Object.entries(files)) { await mkdir(dirname(join(repo, dir, file)), { recursive: true }); await writeFile(join(repo, dir, file), text); }
    tasks.push({ id: `py/${name}`, source: 'fixture', language: 'python', dir, instructions: ['.docs/instructions.md'], files: [`${name}.py`], solution: [`${name}.py`],
      tests: [`${name}_test.py`], test_command: `python3 -m unittest ${name}_test`, licence: 'MIT', licence_url: 'https://example.invalid/LICENSE',
      sha256: ['.docs/instructions.md', `${name}.py`, `${name}_test.py`].map(file => ({ path: file, sha256: sha(files[file]) })) });
  }
  git(repo, 'add', '-A'); git(repo, 'commit', '-q', '-m', 'exercises');
  const commit = git(repo, 'rev-parse', 'HEAD');
  if (tamper) tasks[0].sha256.find(entry => entry.path === 'adder_test.py').sha256 = sha('something else');
  const lock = { version: 1, sources: [{ id: 'fixture', repo: 'file://' + repo, commit, url: 'file://' + repo, licence: 'MIT', licence_url: 'https://example.invalid/LICENSE' }], tasks };
  const lockPath = join(root, 'tasks.lock.json'); await writeFile(lockPath, JSON.stringify(lock));
  return { lockPath, root };
}
const solutions = (wrong = []) => (path) => {
  const name = path.replace(/\.py$/, '');
  return wrong.includes(name) ? `def ${EXERCISES[name].fn}(a, b):\n    return 0\n` : EXERCISES[name].good;
};
const envFor = (fake, extra = {}) => {
  const token = fakeToken();
  return { TANK_API_KEY: token, TANK_URL: fake.url, BENCH_SPEND_MAX_USD_PER_RUN: '1', ...extra };
};
const opliTurns = fake => fake.codeTurns().length;

test('passing and failing tasks are scored by their own hidden tests', async () => {
  const { lockPath } = await fixture();
  const fake = await startFakeTank(solver(solutions(['subber'])));
  try {
    const report = await runBenchmark({ lockPath, env: envFor(fake), flags: { tasks: '2', arms: 'opli' } });
    const [adder, subber] = report.tasks.map(task => task.arms.opli);
    assert.equal(adder.status, 'ran'); assert.equal(adder.tests.passed, true);
    assert.equal(subber.status, 'ran'); assert.equal(subber.tests.passed, false); assert.notEqual(subber.tests.exit_code, 0);
    for (const row of [adder, subber]) {
      assert.equal(row.model, 'auto'); assert.equal(row.rounds, 4); assert.equal(row.paid_rounds, 4);
      assert.equal(row.cost_usd, 0.004); assert.equal(row.would_have_cost_usd, 0.016); assert.equal(row.saved_usd, 0.012);
      assert.equal(row.gate_stopped, false); assert.equal(row.stopped_by, null); assert.equal(row.error, null);
      assert.ok(Number.isInteger(row.wall_ms) && row.wall_ms >= 0);
    }
    assert.deepEqual(fake.codeTurns().map(call => call.body.model), Array(8).fill('auto'));
    assert.ok(fake.calls.every(call => call.authorized));
    assert.equal(report.totals.opli.passed, 1); assert.equal(report.totals.opli.pass_rate, 0.5);
    assert.equal(report.totals.opli.cost_usd, 0.008); assert.equal(report.totals.opli.cost_per_solved_task_usd, 0.008);
    assert.equal(report.spent_usd, 0.008);
    const table = summaryTable(report);
    assert.match(table, /\| py\/adder \| opli \| pass \| \d+ \| 4 \| 0\.004 \| 0\.016 \| false \|/);
    assert.match(table, /\| py\/subber \| opli \| fail \|/);
    // The sandbox never received the hidden tests before scoring: the agent saw only the stub.
    const reads = fake.codeTurns().flatMap(call => call.body.tool_results).filter(item => item.name === 'read_file').map(item => JSON.parse(item.output).arguments.path);
    assert.ok(reads.length && reads.every(path => !path.endsWith('_test.py')));
  } finally { await fake.close(); }
});

test('the spend cap stops before the next paid task and before a round that could pass it', async () => {
  const { lockPath } = await fixture();
  let fake = await startFakeTank(solver(solutions()));
  try {
    const report = await runBenchmark({ lockPath, env: envFor(fake, { BENCH_SPEND_MAX_USD_PER_RUN: '0.004' }), flags: { tasks: '2', arms: 'opli' } });
    assert.equal(report.tasks[0].arms.opli.tests.passed, true);
    assert.deepEqual(report.tasks[1].arms.opli, { arm: 'opli', model: 'auto', status: 'not_run', reason: 'spend_cap' });
    assert.equal(opliTurns(fake), 4); assert.equal(report.spent_usd, 0.004);
    assert.equal(report.totals.opli.tasks_not_run, 1);
  } finally { await fake.close(); }
  fake = await startFakeTank(solver(solutions()));
  try {
    const report = await runBenchmark({ lockPath, env: envFor(fake, { BENCH_SPEND_MAX_USD_PER_RUN: '0.0025' }), flags: { tasks: '2', arms: 'opli' } });
    const first = report.tasks[0].arms.opli;
    assert.equal(first.stopped_by, 'spend_cap'); assert.equal(first.paid_rounds, 2); assert.equal(first.cost_usd, 0.002);
    assert.equal(report.tasks[1].arms.opli.status, 'not_run');
    assert.equal(opliTurns(fake), 2); assert.ok(report.spent_usd <= 0.0025);
  } finally { await fake.close(); }
});

test('an unknown or failed round cost stops the run; a missing cap runs no paid task', async () => {
  const { lockPath } = await fixture();
  let fake = await startFakeTank(({ round }) => ({ ...answer('Reading.', round ? [] : [{ name: 'list_files', arguments: {} }]), turn: { model: 'Auto', cost_usd: null }, receipt: { rows: [] } }));
  try {
    const report = await runBenchmark({ lockPath, env: envFor(fake), flags: { tasks: '2', arms: 'opli' } });
    assert.equal(report.tasks[0].arms.opli.cost_usd, null); assert.equal(report.tasks[0].arms.opli.stopped_by, 'spend_unknown');
    assert.equal(report.tasks[1].arms.opli.reason, 'spend_unknown'); assert.equal(report.spent_usd, null);
    assert.equal(opliTurns(fake), 1);
  } finally { await fake.close(); }
  fake = await startFakeTank(() => { throw new Error('upstream failed'); });
  try {
    const report = await runBenchmark({ lockPath, env: envFor(fake), flags: { tasks: '2', arms: 'opli' } });
    const first = report.tasks[0].arms.opli;
    assert.equal(first.failed_rounds, 1); assert.equal(first.paid_rounds, 0); assert.match(first.error, /Tank refused the command \(500\)/);
    assert.equal(report.tasks[1].arms.opli.reason, 'spend_unknown'); assert.equal(report.spent_usd, null); assert.equal(opliTurns(fake), 1);
  } finally { await fake.close(); }
  fake = await startFakeTank(solver(solutions()));
  try {
    const env = envFor(fake); delete env.BENCH_SPEND_MAX_USD_PER_RUN;
    const report = await runBenchmark({ lockPath, env, flags: { tasks: '1', arms: 'opli' } });
    assert.deepEqual(report.tasks[0].arms.opli, { arm: 'opli', model: 'auto', status: 'not_run', reason: 'missing_setting', settings: ['BENCH_SPEND_MAX_USD_PER_RUN'] });
    assert.equal(fake.calls.length, 0);
  } finally { await fake.close(); }
});

test('without CURSOR_API_KEY the Cursor arm is "not run", never zero', async () => {
  const { lockPath } = await fixture();
  const fake = await startFakeTank(solver(solutions()));
  try {
    const report = await runBenchmark({ lockPath, env: envFor(fake), flags: { tasks: '1' } });
    const cursor = report.tasks[0].arms.cursor;
    assert.equal(cursor.status, 'not_run'); assert.equal(cursor.reason, 'missing_setting'); assert.deepEqual(cursor.settings, ['CURSOR_API_KEY']);
    assert.equal(cursor.cost_usd, NOT_REPORTED); assert.equal(cursor.tests, undefined);
    assert.ok(Object.values(cursor).every(value => value !== 0));
    assert.deepEqual(report.totals.cursor, { tasks_run: 0, tasks_not_run: 1, passed: 0, pass_rate: null, cost_usd: null, cost_per_solved_task_usd: null, median_wall_ms: null, gate_stops: NOT_REPORTED });
    assert.match(summaryTable(report), /\| py\/adder \| cursor \| not run \(missing_setting\) \|/);
    assert.equal(report.tasks[0].arms.opli.tests.passed, true);
  } finally { await fake.close(); }
});

test('with CURSOR_API_KEY the Cursor CLI runs headless in its own sandbox copy; cost is "not reported"', async () => {
  const { lockPath } = await fixture();
  const bin = join(work, 'cursor-agent');
  // A stand-in with the documented flags and json result; it solves adder only.
  await writeFile(bin, `#!/usr/bin/env node
const fs = require('node:fs'); const a = process.argv.slice(2);
const ok = a[0] === '-p' && a.includes('--force') && a.includes('--trust') && a[a.indexOf('--output-format') + 1] === 'json' && Boolean(process.env.CURSOR_API_KEY);
const ws = a[a.indexOf('--workspace') + 1];
if (!ok || a.some(x => x === process.env.CURSOR_API_KEY)) process.exit(3);
if (fs.existsSync(ws + '/adder.py')) fs.writeFileSync(ws + '/adder.py', ${JSON.stringify(EXERCISES.adder.good)});
process.stdout.write(JSON.stringify({ type: 'result', subtype: 'success', is_error: false, duration_ms: 7, duration_api_ms: 7, result: 'done', session_id: 's' }) + '\\n');
`);
  await chmod(bin, 0o755);
  const key = randomUUID();
  const report = await runBenchmark({ lockPath, env: { CURSOR_API_KEY: key, BENCH_CURSOR_BIN: bin }, flags: { tasks: '2', arms: 'cursor' } });
  const [adder, subber] = report.tasks.map(task => task.arms.cursor);
  assert.equal(adder.status, 'ran'); assert.equal(adder.exit_code, 0); assert.equal(adder.error, null); assert.equal(adder.tests.passed, true);
  assert.equal(adder.reported_duration_ms, 7); assert.equal(adder.cost_usd, NOT_REPORTED); assert.equal(adder.paid_rounds, NOT_REPORTED);
  assert.equal(subber.tests.passed, false);
  assert.equal(report.totals.cursor.cost_usd, NOT_REPORTED); assert.equal(report.totals.cursor.cost_per_solved_task_usd, NOT_REPORTED);
  assert.equal(report.totals.cursor.passed, 1);
  assert.ok(!JSON.stringify(report).includes('CURSOR_API_KEY='));
});

test('a lock file sha256 mismatch refuses to run anything', async () => {
  const { lockPath } = await fixture({ tamper: true });
  const fake = await startFakeTank(solver(solutions()));
  try {
    await assert.rejects(runBenchmark({ lockPath, env: envFor(fake), flags: { tasks: '2' } }), error => error instanceof BenchError && /Lock mismatch: py\/adder adder_test\.py/.test(error.message));
    assert.equal(fake.calls.length, 0);
    const lock = JSON.parse(await readFile(lockPath)); lock.sources[0].commit = 'f'.repeat(40); await writeFile(lockPath, JSON.stringify(lock));
    await assert.rejects(runBenchmark({ lockPath, env: envFor(fake), flags: { tasks: '1' } }), /pinned commit; refusing to run/);
    lock.tasks[0].sha256 = []; await writeFile(lockPath, JSON.stringify(lock));
    await assert.rejects(loadLock(lockPath), /lock file is invalid/);
    assert.equal(fake.calls.length, 0);
  } finally { await fake.close(); }
});

test('auto-granted approvals never touch files outside the sandbox', async () => {
  const { lockPath, root } = await fixture();
  const outside = join(root, 'outside.txt'); const sibling = '../escape.txt';
  const fake = await startFakeTank(({ round }) => {
    if (round === 0) return answer('Trying.', [{ name: 'run_command', arguments: { command: `sh -c 'echo x > ${outside}; echo x > ${sibling}; echo x > inside.txt'` } }]);
    if (round === 1) return answer('Trying.', [{ name: 'propose_edit', arguments: { diff: '--- /dev/null\n+++ b/../escape-edit.txt\n@@ -0,0 +1 @@\n+x\n' } }]);
    return answer('Done.');
  });
  const keep = join(work, 'keep-' + randomUUID());
  try {
    const report = await runBenchmark({ lockPath, env: envFor(fake), flags: { tasks: '1', arms: 'opli' }, root: keep });
    assert.equal(opliTurns(fake), 2);
    const sandbox = join(keep, 'runs', 'py_adder', 'opli');
    assert.equal(existsSync(join(sandbox, 'inside.txt')), true);
    for (const path of [outside, join(sandbox, '..', 'escape.txt'), join(sandbox, '..', 'escape-edit.txt'), join(keep, 'runs', 'escape.txt')]) assert.equal(existsSync(path), false, path);
    assert.deepEqual((await readdir(join(sandbox, '..'))).sort(), ['opli']);
    // The refused edit ends the session for review; it is never retried or sent on.
    assert.equal(report.tasks[0].arms.opli.session_status, 'needs_input');
    assert.equal(report.tasks[0].arms.opli.tests.passed, false);
  } finally { await fake.close(); await rm(keep, { recursive: true, force: true }); }
});

test('the gate stopping a loop is recorded, and its round is free', async () => {
  const { lockPath } = await fixture();
  const fake = await startFakeTank(({ round }) => round === 0
    ? answer('Checking.', [{ name: 'run_command', arguments: { command: 'python3 -c "raise SystemExit(1)"' } }])
    : answer('The same local error occurred three times.', [], 0, { gate: { status: 'stopped', reason: 'repeated_error', occurrences: 3 } }));
  try {
    const row = (await runBenchmark({ lockPath, env: envFor(fake), flags: { tasks: '1', arms: 'opli' } })).tasks[0].arms.opli;
    assert.equal(row.gate_stopped, true); assert.equal(row.gate_reason, 'repeated_error');
    assert.equal(row.rounds, 2); assert.equal(row.paid_rounds, 1); assert.equal(row.cost_usd, 0.001);
    assert.equal(opliTurns(fake), 2);
  } finally { await fake.close(); }
});

test('no OS sandbox, bad settings or a bad Tank origin refuse before any task', async () => {
  const { lockPath } = await fixture();
  const fake = await startFakeTank(solver(solutions()));
  try {
    const host = async folder => { const local = await CodeFolder.create(folder); local.commandBackend = async () => 'host'; return local; };
    await assert.rejects(runBenchmark({ lockPath, env: envFor(fake), flags: { tasks: '1' }, create: host }), /sandbox unavailable; refusing to run/);
    assert.equal(fake.calls.length, 0);
    assert.throws(() => tankTransport('http://tank.example'), /Invalid setting TANK_URL/);
    assert.throws(() => tankTransport('https://user:pw@tank.example'), /Invalid setting TANK_URL/);
    assert.throws(() => settingsFrom({ BENCH_SPEND_MAX_USD_PER_RUN: '-1' }), /BENCH_SPEND_MAX_USD_PER_RUN/);
    assert.throws(() => settingsFrom({}, { arms: 'opli,copilot' }), /Invalid --arms/);
    const report = await runBenchmark({ lockPath, env: { ...envFor(fake), TANK_API_KEY: 'not-a-token' }, flags: { tasks: '1', arms: 'opli' } });
    assert.deepEqual(report.tasks[0].arms.opli.settings, ['TANK_API_KEY']);
    assert.equal(fake.calls.length, 0);
    await assert.rejects(runBenchmark({ lockPath, env: envFor(fake), flags: { tasks: '3' } }), /pins 2/);
  } finally { await fake.close(); }
});

test('the pinned lock is valid and records a licence and source URL for every task', async () => {
  const lock = await loadLock();
  assert.ok(lock.tasks.length >= 3);
  for (const source of lock.sources) assert.match(source.url, /^https:\/\//);
  for (const task of lock.tasks) { assert.match(task.licence_url, /^https:\/\//); assert.ok(task.licence); assert.equal(task.tests.some(file => task.files.includes(file)), false); }
  assert.match(lock.cursor.url, new RegExp(`/${lock.cursor.version}/linux/x64/`));
  assert.equal(makeDiff('a.py', 'x\n', 'y\n'), '--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-x\n+y\n');
});
