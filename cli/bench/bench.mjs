// OPLI benchmark (founder, 6 Nov 2026: side by side with Cursor on the same prompts).
// Real coding tasks that carry their own tests, pinned in tasks.lock.json and fetched at
// run time. Each task runs in a fresh sandbox copy per arm; its hidden tests decide.
// OPLI's arm is the CLI's own code session through Tank Auto: no model is chosen here and
// no provider is called. Nothing is reported that was not measured.
import { createHash } from 'node:crypto';
import { execFile, spawn } from 'node:child_process';
import { cp, mkdir, mkdtemp, readFile, realpath, rm, writeFile, access } from 'node:fs/promises';
import { constants } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { performance } from 'node:perf_hooks';
import { promisify } from 'node:util';
import { Tank, originFor, receiptLines, safe, session } from '../src/client.mjs';
import { codeSession } from '../src/code-mode.mjs';
import { CodeFolder, LIMITS, redactSecrets } from '../src/code-tools.mjs';

const run = promisify(execFile);
export const LOCK = new URL('./tasks.lock.json', import.meta.url);
export const ARMS = Object.freeze(['opli', 'cursor']);
export const NOT_REPORTED = 'not reported';
const SANDBOXED = new Set(['bwrap', 'seatbelt']);
const USD = /^(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,6})?$/;
const HEX = /^[0-9a-f]{64}$/;
const COMMIT = /^[0-9a-f]{40}$/;
const SAFE_PATH = /^(?!\/)(?!.*(?:^|\/)\.\.(?:\/|$))[A-Za-z0-9_.\/-]+$/;

export class BenchError extends Error {}
class BenchStop extends Error { constructor(reason) { super(reason); this.reason = reason; } }

const inside = (root, path) => { const rel = relative(root, path); return rel !== '' && rel !== '..' && !rel.startsWith('..' + sep) && !isAbsolute(rel); };
const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');
const micros = usd => Math.round(usd * 1e6);
const dollars = value => value === null ? null : Math.round(value) / 1e6;
const finite = value => typeof value === 'number' && Number.isFinite(value) && value >= 0;

// ---------------------------------------------------------------- settings

/** Settings are read by name only; their values never enter results or logs. */
export function settingsFrom(env, flags = {}) {
  const arms = String(flags.arms ?? 'opli,cursor').split(',').map(arm => arm.trim()).filter(Boolean);
  if (!arms.length || arms.some(arm => !ARMS.includes(arm)) || new Set(arms).size !== arms.length) throw new BenchError('Invalid --arms; use opli, cursor or opli,cursor.');
  const cap = (env.BENCH_SPEND_MAX_USD_PER_RUN ?? '').trim();
  if (cap && !USD.test(cap)) throw new BenchError('Invalid setting BENCH_SPEND_MAX_USD_PER_RUN.');
  const timeout = Number(flags['time-limit'] ?? 900);
  if (!Number.isInteger(timeout) || timeout < 10 || timeout > 3600) throw new BenchError('Invalid --time-limit; seconds between 10 and 3600.');
  return {
    arms, tasks: String(flags.tasks ?? env.BENCH_TASKS ?? '3').trim() || '3',
    spendMax: cap ? micros(Number(cap)) : null, timeoutMs: timeout * 1000,
    token: (env.TANK_API_KEY ?? '').trim() || null, tankUrl: (env.TANK_URL ?? '').trim() || null,
    cursorKey: Boolean((env.CURSOR_API_KEY ?? '').trim()), cursorBin: (env.BENCH_CURSOR_BIN ?? '').trim() || 'cursor-agent',
  };
}

/** TANK_URL only redirects the origin the token's region selects (for the server move). */
export function tankTransport(url, base = fetch) {
  if (!url) return base;
  let target;
  try { target = new URL(url); } catch { throw new BenchError('Invalid setting TANK_URL.'); }
  const loopback = ['127.0.0.1', 'localhost', '[::1]'].includes(target.hostname);
  if (target.username || target.password || target.search || target.hash || !['/', ''].includes(target.pathname)
      || !(target.protocol === 'https:' || (target.protocol === 'http:' && loopback))) throw new BenchError('Invalid setting TANK_URL.');
  return (input, init) => { const from = new URL(input); return base(target.origin + from.pathname + from.search, init); };
}

// ---------------------------------------------------------------- lock and fetch

export async function loadLock(path = LOCK) {
  const lock = JSON.parse(await readFile(path, 'utf8'));
  const sources = new Map((lock.sources ?? []).map(source => [source.id, source]));
  const valid = lock.version === 1 && Array.isArray(lock.tasks) && lock.tasks.length && [...sources.values()].every(source =>
    typeof source.id === 'string' && typeof source.repo === 'string' && COMMIT.test(source.commit) && typeof source.licence === 'string' && typeof source.licence_url === 'string')
    && lock.tasks.every(task => typeof task.id === 'string' && sources.has(task.source) && SAFE_PATH.test(task.dir)
      && typeof task.licence === 'string' && typeof task.licence_url === 'string' && typeof task.test_command === 'string'
      && [task.instructions, task.files, task.tests].every(list => Array.isArray(list) && list.every(item => SAFE_PATH.test(item)))
      && task.files.length && task.tests.length
      && Array.isArray(task.sha256) && task.sha256.every(entry => typeof entry?.path === 'string' && HEX.test(entry.sha256 ?? ''))
      && [...task.instructions, ...task.files, ...task.tests].every(item => task.sha256.filter(entry => entry.path === item).length === 1)
      && task.sha256.length === task.instructions.length + task.files.length + task.tests.length);
  if (!valid || new Set(lock.tasks.map(task => task.id)).size !== lock.tasks.length) throw new BenchError('Benchmark lock file is invalid.');
  return { ...lock, sourceMap: sources, digest: sha256(await readFile(path)) };
}

export function selectTasks(lock, spec) {
  if (/^[1-9][0-9]*$/.test(spec)) {
    const count = Number(spec);
    if (count > lock.tasks.length) throw new BenchError(`BENCH_TASKS asks for ${count} tasks; the lock pins ${lock.tasks.length}.`);
    return lock.tasks.slice(0, count);
  }
  const ids = spec.split(',').map(id => id.trim()).filter(Boolean);
  const chosen = ids.map(id => lock.tasks.find(task => task.id === id));
  if (!ids.length || chosen.some(task => !task) || new Set(ids).size !== ids.length) throw new BenchError('BENCH_TASKS names a task that is not in the lock.');
  return chosen;
}

const git = (cwd, args) => run('git', ['-c', 'core.hooksPath=/dev/null', '-c', 'protocol.file.allow=always', ...args],
  { cwd, maxBuffer: 64 * 1024 * 1024, env: { PATH: process.env.PATH, HOME: process.env.HOME ?? tmpdir(), GIT_CONFIG_NOSYSTEM: '1', GIT_TERMINAL_PROMPT: '0', LANG: 'C.UTF-8' } });

/** Fetch each pinned commit and refuse the whole run on any commit or sha256 mismatch. */
export async function fetchSources(lock, tasks, root) {
  const checkouts = new Map();
  for (const id of new Set(tasks.map(task => task.source))) {
    const source = lock.sourceMap.get(id);
    const dir = join(root, 'sources', id);
    await mkdir(dir, { recursive: true });
    try {
      await git(dir, ['init', '-q']);
      await git(dir, ['fetch', '-q', '--depth', '1', '--no-tags', source.repo, source.commit]);
      const { stdout } = await git(dir, ['rev-parse', 'FETCH_HEAD']);
      if (stdout.trim() !== source.commit) throw new BenchError(`Source ${id} did not return the pinned commit; refusing to run.`);
      await git(dir, ['checkout', '-q', source.commit, '--', ...tasks.filter(task => task.source === id).map(task => task.dir)]);
    } catch (error) {
      if (error instanceof BenchError) throw error;
      throw new BenchError(`Source ${id} could not be fetched at the pinned commit; refusing to run.`);
    }
    checkouts.set(id, dir);
  }
  for (const task of tasks) {
    for (const { path: file, sha256: expected } of task.sha256) {
      let bytes;
      try { bytes = await readFile(join(checkouts.get(task.source), task.dir, file)); } catch { bytes = null; }
      if (!bytes || sha256(bytes) !== expected) throw new BenchError(`Lock mismatch: ${task.id} ${file} does not match its pinned sha256; refusing to run.`);
    }
  }
  return checkouts;
}

export async function promptFor(task, from) {
  const parts = [];
  for (const file of task.instructions) parts.push((await readFile(join(from, file), 'utf8')).trim());
  return `${parts.join('\n\n')}\n\n####\n\nUse the above instructions to modify the supplied files: ${task.files.join(' ')}\n`
    + 'Don\'t change the names of existing functions or classes, as they may be referenced from other code like unit tests, etc.\n'
    + 'Only use standard libraries, don\'t suggest installing any packages.\n';
}

// ---------------------------------------------------------------- sandbox

/** A fresh git repository holding the task's starting files only; hidden tests stay out. */
export async function makeSandbox(root, task, arm, from) {
  const work = join(root, 'runs', task.id.replace(/[^A-Za-z0-9_.-]+/g, '_'), arm);
  await mkdir(work, { recursive: true });
  for (const file of task.files) {
    await mkdir(dirname(join(work, file)), { recursive: true });
    await cp(join(from, file), join(work, file));
  }
  await git(work, ['init', '-q']);
  await git(work, ['add', '--', ...task.files]);
  await git(work, ['-c', 'user.name=bench', '-c', 'user.email=bench@invalid', '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', 'start']);
  return realpath(work);
}

/** The CLI's own CodeFolder, only inside this sandbox, and only with an OS sandbox for commands. */
export const confinedFolder = (sandbox, create = CodeFolder.create) => async folder => {
  const real = await realpath(resolve(folder));
  if (real !== sandbox && !inside(sandbox, real)) throw new BenchError('Benchmark folder refused.');
  const local = await create(real);
  if (local.root !== sandbox || !SANDBOXED.has(await local.commandBackend())) throw new BenchError('Benchmark sandbox unavailable.');
  return local;
};

/** Hidden tests are copied in after the arm finishes and run in the same OS sandbox. */
export async function score(task, work, from, create = CodeFolder.create) {
  for (const file of task.tests) {
    await mkdir(dirname(join(work, file)), { recursive: true });
    await rm(join(work, file), { force: true, recursive: true });
    await cp(join(from, file), join(work, file));
  }
  const local = await confinedFolder(work, create)(work);
  let result;
  try {
    const prepared = await local.prepareCommand(task.test_command);
    result = await local.command(prepared.command, {}, LIMITS.commandMs, prepared.mounts);
  } catch { throw new BenchError(`Hidden tests for ${task.id} could not run in the sandbox; refusing to report.`); }
  return { passed: result.code === 0 && !result.timed_out, exit_code: result.code, timed_out: result.timed_out };
}

// ---------------------------------------------------------------- spend

/** Micro-dollars. A run stops before the next paid round or task once the cap is reached. */
export class Ledger {
  constructor(cap) { this.cap = cap; this.spent = 0; this.largest = 0; this.unknown = false; }
  blocked() {
    if (this.cap === null) return 'missing_setting';
    if (this.unknown) return 'spend_unknown';
    if (this.spent >= this.cap || this.spent + this.largest > this.cap) return 'spend_cap';
    return null;
  }
  add(cost) {
    if (cost === null) { this.unknown = true; return; }
    this.spent += cost; this.largest = Math.max(this.largest, cost);
  }
}

export function roundOf(plan) {
  const rows = Array.isArray(plan?.receipt?.rows) ? plan.receipt.rows : [];
  const sum = key => rows.length && rows.every(row => finite(row[key])) ? rows.reduce((total, row) => total + micros(row[key]), 0) : null;
  const cost = finite(plan?.turn?.cost_usd) ? micros(plan.turn.cost_usd) : sum('cost_usd');
  return {
    cost, baseline: sum('baseline_cost_usd'), saved: sum('saved_usd'), paid: cost === null || cost > 0,
    gate: plan?.gate?.status === 'stopped' ? String(plan.gate.reason ?? 'stopped') : null,
    held: typeof plan?.preflight?.status === 'string' ? plan.preflight.status : typeof plan?.finish?.status === 'string' ? plan.finish.status : null,
  };
}

const total = (rounds, key) => rounds.every(round => round[key] !== null) ? rounds.reduce((sum, round) => sum + round[key], 0) : null;
const NO_MCP = () => ({ tools: async () => [], call: async () => ({ error: 'Code tool refused.' }), close: async () => {} });

// ---------------------------------------------------------------- arms

export async function opliArm({ task, work, prompt, settings, ledger, transport = fetch, create = CodeFolder.create }) {
  const base = { arm: 'opli', model: 'auto' };
  if (!settings.token) return { ...base, status: 'not_run', reason: 'missing_setting', settings: ['TANK_API_KEY'] };
  try { originFor(settings.token); } catch { return { ...base, status: 'not_run', reason: 'invalid_setting', settings: ['TANK_API_KEY'] }; }
  const blocked = ledger.blocked();
  if (blocked) return { ...base, status: 'not_run', reason: blocked, ...(blocked === 'missing_setting' ? { settings: ['BENCH_SPEND_MAX_USD_PER_RUN'] } : {}) };
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), settings.timeoutMs);
  const rounds = []; let failedRounds = 0; let stoppedBy = null; let error = null; let result = null;
  const started = performance.now();
  try {
    const route = tankTransport(settings.tankUrl, transport);
    const token = await session({ get: async () => settings.token }, route);
    const tank = new Tank(token, route, controller.signal);
    // Only JSON calls are exposed, so every code turn passes this meter before Tank routes a token.
    const metered = {
      json: async (path, body, method) => {
        if (!/\/code-turn$/.test(path)) return tank.json(path, body, method);
        const why = ledger.blocked();
        if (why) throw new BenchStop(why);
        let plan;
        // A failed code turn may still have been charged: spend becomes unknown and the run stops.
        try { plan = await tank.json(path, body, method); } catch (failure) { failedRounds++; ledger.add(null); throw failure; }
        const round = roundOf(plan);
        rounds.push(round); ledger.add(round.paid ? round.cost : 0);
        return plan;
      },
    };
    const io = {
      interactive: true, signal: controller.signal, write() {},
      // Approvals are granted only for this sandbox's edits and OS-sandboxed commands.
      prompt: async label => label === 'Apply [y/N] ' || label === 'Run [y/N] ' ? 'y' : null,
    };
    result = await codeSession(metered, work, 'auto', io, receiptLines, safe, { task: prompt, createFolder: confinedFolder(work, create), createMCP: NO_MCP });
  } catch (caught) {
    if (caught instanceof BenchStop) stoppedBy = caught.reason;
    else if (controller.signal.aborted) stoppedBy = 'time_limit';
    else error = caught instanceof BenchError ? caught.message : safe(redactSecrets(String(caught?.message ?? 'Code task failed.'))).slice(0, 200);
  } finally { clearTimeout(timer); }
  const cost = total(rounds, 'cost');
  const gate = rounds.find(round => round.gate);
  return {
    ...base, status: 'ran', wall_ms: Math.round(performance.now() - started), session_status: result?.status ?? null,
    rounds: rounds.length, failed_rounds: failedRounds, paid_rounds: rounds.filter(round => round.paid).length,
    cost_usd: dollars(cost), would_have_cost_usd: dollars(total(rounds, 'baseline')), saved_usd: dollars(total(rounds, 'saved')),
    gate_stopped: Boolean(gate), gate_reason: gate?.gate ?? null, tank_holds: rounds.map(round => round.held).filter(Boolean),
    stopped_by: stoppedBy, error,
  };
}

/** Cursor's documented headless CLI: -p, --output-format json, --force, --trust, --workspace. */
export async function cursorArm({ work, prompt, settings, env = process.env, spawnCursor = spawn }) {
  const base = { arm: 'cursor', model: 'cursor default', cost_usd: NOT_REPORTED, paid_rounds: NOT_REPORTED, would_have_cost_usd: NOT_REPORTED, gate_stopped: NOT_REPORTED };
  if (!settings.cursorKey) return { ...base, status: 'not_run', reason: 'missing_setting', settings: ['CURSOR_API_KEY'] };
  if (isAbsolute(settings.cursorBin)) {
    try { await access(settings.cursorBin, constants.X_OK); } catch { return { ...base, status: 'not_run', reason: 'cursor_cli_missing' }; }
  }
  const started = performance.now();
  const outcome = await new Promise(resolveOutcome => {
    let stdout = ''; let size = 0; let timedOut = false;
    // The key reaches the child through its environment only, never argv or results.
    const key = env.CURSOR_API_KEY.trim();
    const childEnv = { PATH: process.env.PATH, HOME: process.env.HOME ?? tmpdir(), LANG: 'C.UTF-8', CURSOR_API_KEY: key };
    let child;
    try {
      child = spawnCursor(settings.cursorBin, ['-p', '--output-format', 'json', '--force', '--trust', '--workspace', work, prompt],
        { cwd: work, env: childEnv, stdio: ['ignore', 'pipe', 'ignore'], detached: process.platform !== 'win32' });
    } catch { resolveOutcome({ missing: true }); return; }
    const timer = setTimeout(() => { timedOut = true; try { process.kill(-child.pid, 'SIGKILL'); } catch { child.kill('SIGKILL'); } }, settings.timeoutMs);
    child.stdout.on('data', chunk => { size += chunk.length; if (size <= 4_000_000) stdout += chunk; });
    child.on('error', error => { clearTimeout(timer); resolveOutcome({ missing: error.code === 'ENOENT', code: null, stdout, timedOut }); });
    child.on('close', code => { clearTimeout(timer); resolveOutcome({ code, stdout, timedOut }); });
  });
  if (outcome.missing) return { ...base, status: 'not_run', reason: 'cursor_cli_missing' };
  let report = null;
  try { report = JSON.parse(outcome.stdout.trim().split('\n').at(-1)); } catch { report = null; }
  const reportedCost = [report?.total_cost_usd, report?.cost_usd].find(finite);
  return {
    ...base, status: 'ran', wall_ms: Math.round(performance.now() - started),
    reported_duration_ms: Number.isFinite(report?.duration_ms) ? report.duration_ms : NOT_REPORTED,
    ...(reportedCost !== undefined ? { cost_usd: reportedCost } : {}),
    exit_code: outcome.code, stopped_by: outcome.timedOut ? 'time_limit' : null,
    error: outcome.code === 0 && report?.is_error !== true ? null : 'Cursor CLI reported an error.',
  };
}

// ---------------------------------------------------------------- run and report

const median = values => {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b); const middle = sorted.length >> 1;
  return sorted.length % 2 ? sorted[middle] : Math.round((sorted[middle - 1] + sorted[middle]) / 2);
};

export function totals(results, arm) {
  const rows = results.map(task => task.arms[arm]).filter(row => row?.status === 'ran');
  const passed = rows.filter(row => row.tests?.passed).length;
  const measured = rows.every(row => typeof row.cost_usd === 'number');
  const cost = measured ? dollars(rows.reduce((sum, row) => sum + micros(row.cost_usd), 0)) : null;
  return {
    tasks_run: rows.length, tasks_not_run: results.length - rows.length, passed,
    pass_rate: rows.length ? passed / rows.length : null,
    cost_usd: rows.length ? (measured ? cost : NOT_REPORTED) : null,
    cost_per_solved_task_usd: !rows.length || !passed ? null : measured ? dollars(micros(cost) / passed) : NOT_REPORTED,
    median_wall_ms: median(rows.map(row => row.wall_ms)),
    gate_stops: arm === 'opli' ? rows.filter(row => row.gate_stopped).length : NOT_REPORTED,
  };
}

export async function runBenchmark({ lockPath = LOCK, env = process.env, flags = {}, transport = fetch, create = CodeFolder.create, spawnCursor = spawn, root: given } = {}) {
  const settings = settingsFrom(env, flags);
  const lock = await loadLock(lockPath);
  const tasks = selectTasks(lock, settings.tasks);
  const root = given ?? await realpath(await mkdtemp(join(tmpdir(), 'opli-bench-')));
  try {
    // Approvals are auto-granted, so refuse the whole run without an OS sandbox for commands.
    const probe = join(root, 'probe'); await mkdir(probe, { recursive: true }); await git(probe, ['init', '-q']);
    if (!SANDBOXED.has(await (await create(probe)).commandBackend())) throw new BenchError('Benchmark sandbox unavailable; refusing to run.');
    const checkouts = await fetchSources(lock, tasks, root);
    const ledger = new Ledger(settings.spendMax);
    const results = [];
    for (const task of tasks) {
      const from = join(checkouts.get(task.source), task.dir);
      const prompt = await promptFor(task, from);
      const row = { id: task.id, source: task.source, licence: task.licence, arms: {} };
      for (const arm of settings.arms) {
        const work = await makeSandbox(root, task, arm, from);
        const outcome = arm === 'opli'
          ? await opliArm({ task, work, prompt, settings, ledger, transport, create })
          : await cursorArm({ work, prompt, settings, env, spawnCursor });
        if (outcome.status === 'ran') outcome.tests = await score(task, work, from, create);
        row.arms[arm] = outcome;
      }
      results.push(row);
    }
    const source = [...new Set(tasks.map(task => task.source))].map(id => {
      const { repo, commit, url, licence, licence_url } = lock.sourceMap.get(id);
      return { id, repo, commit, url, licence, licence_url };
    });
    return {
      version: 1, lock_sha256: lock.digest, sources: source, cursor_cli: lock.cursor ?? null,
      settings: { arms: settings.arms, tasks: tasks.length, time_limit_ms: settings.timeoutMs,
        spend_max_usd: settings.spendMax === null ? null : dollars(settings.spendMax), opli_model: 'auto' },
      spent_usd: settings.arms.includes('opli') ? (ledger.unknown ? null : dollars(ledger.spent)) : null,
      tasks: results, totals: Object.fromEntries(settings.arms.map(arm => [arm, totals(results, arm)])),
    };
  } finally { if (!given) await rm(root, { recursive: true, force: true }); }
}

const cell = value => value === null || value === undefined ? '—' : typeof value === 'number' ? String(value) : String(value).replace(/\|/g, '/');
const outcomeOf = row => row.status !== 'ran' ? `not run (${row.reason})` : row.tests?.passed ? 'pass' : 'fail';

export function summaryTable(report) {
  const lines = ['| task | arm | result | wall ms | paid rounds | cost usd | would have cost usd | gate stopped |', '|---|---|---|---|---|---|---|---|'];
  for (const task of report.tasks) for (const [arm, row] of Object.entries(task.arms)) {
    lines.push(`| ${cell(task.id)} | ${arm} | ${cell(outcomeOf(row))} | ${cell(row.wall_ms)} | ${cell(row.paid_rounds)} | ${cell(row.cost_usd)} | ${cell(row.would_have_cost_usd)} | ${cell(row.gate_stopped)} |`);
  }
  lines.push('', '| arm | run | passed | pass rate | cost usd | cost per solved task usd | median wall ms |', '|---|---|---|---|---|---|---|');
  for (const [arm, sum] of Object.entries(report.totals)) {
    lines.push(`| ${arm} | ${sum.tasks_run} | ${sum.passed} | ${cell(sum.pass_rate)} | ${cell(sum.cost_usd)} | ${cell(sum.cost_per_solved_task_usd)} | ${cell(sum.median_wall_ms)} |`);
  }
  return lines.join('\n') + '\n';
}

export async function writeReport(report, out, summary) {
  if (out) { await mkdir(dirname(resolve(out)), { recursive: true }); await writeFile(out, JSON.stringify(report, null, 2) + '\n'); }
  if (summary) await writeFile(summary, summaryTable(report), { flag: 'a' });
}
