// A fake Tank for the benchmark tests: scripted code turns over real HTTP on loopback.
// Run directly, it serves the pinned tasks' own reference solutions (.meta/example.py)
// from a local checkout, so the runner can be proven end to end without a live Tank:
//   node test/fixtures/bench-tank.mjs --source <checkout of the pinned commit> [--fail id,...]
import { createServer } from 'node:http';
import { randomBytes, randomUUID } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync, existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

/** A personal-token envelope made at run time; it is valid only for the fake Tank. */
export const fakeToken = () => `tv1.us-east.${randomBytes(16).toString('hex')}.${randomBytes(32).toString('base64url')}`;

/** The unified diff format the CLI's propose_edit accepts, made with git itself. */
export function makeDiff(name, before, after) {
  const dir = mkdtempSync(join(tmpdir(), 'bench-diff-'));
  try {
    writeFileSync(join(dir, 'a'), before); writeFileSync(join(dir, 'b'), after);
    let out = '';
    try { execFileSync('git', ['diff', '--no-index', '--no-color', '-U3', 'a', 'b'], { cwd: dir }); }
    catch (error) { out = error.stdout.toString(); }
    const lines = out.split('\n'); const start = lines.findIndex(line => line.startsWith('@@'));
    return [`--- a/${name}`, `+++ b/${name}`, ...lines.slice(start)].join('\n');
  } finally { rmSync(dir, { recursive: true, force: true }); }
}

export const receiptFor = (cost, baseline = cost * 4) => ({
  rows: [{ cost_usd: cost, baseline_cost_usd: baseline, saved_usd: baseline - cost }],
  totals: { cost_usd: cost, baseline_cost_usd: baseline, saved_usd: baseline - cost },
});
export const answer = (text, requests = [], cost = 0.001, extra = {}) => ({ answer: text, requests, cards: [], receipt: receiptFor(cost), turn: { model: 'Auto', cost_usd: cost }, ...extra });
export const filesIn = text => (/supplied files: (.+)\n/.exec(text)?.[1] ?? '').split(' ').filter(Boolean);
const readText = results => Object.fromEntries(results.filter(item => item.name === 'read_file').map(item => {
  const { arguments: args, result } = JSON.parse(item.output); return [args.path, result.text];
}));

/** read_file → propose_edit with the given solution → run_command → done: four paid rounds. */
export const solver = (solution, { cost = 0.001 } = {}) => ({ text, round, results }) => {
  const files = filesIn(text);
  if (round === 0) return answer('Reading the files.', files.map(path => ({ name: 'read_file', arguments: { path } })), cost);
  if (round === 1) {
    const before = readText(results); const diff = files.map(path => makeDiff(path, before[path], solution(path, text) ?? before[path])).filter(d => d.includes('@@')).join('');
    return answer('Editing.', diff ? [{ name: 'propose_edit', arguments: { diff } }] : [], cost);
  }
  if (round === 2) return answer('Checking.', [{ name: 'run_command', arguments: { command: `python3 -m py_compile ${files.join(' ')}` } }], cost);
  return answer('Done.', [], cost);
};

/** Starts the fake on 127.0.0.1. script({ text, round, results, body, calls }) returns each code turn. */
export async function startFakeTank(script) {
  const calls = []; const rounds = new Map();
  const server = createServer(async (request, response) => {
    let raw = ''; for await (const chunk of request) raw += chunk;
    const body = raw ? JSON.parse(raw) : undefined;
    calls.push({ method: request.method, path: request.url, body, authorized: /^Bearer tv1\./.test(request.headers.authorization ?? '') });
    const send = (status, value) => { response.writeHead(status, { 'content-type': 'application/json' }); response.end(JSON.stringify(value)); };
    if (!/^Bearer tv1\./.test(request.headers.authorization ?? '')) return send(401, {});
    if (request.method === 'POST' && request.url === '/v1/command/threads') return send(200, { thread_id: randomUUID() });
    if (request.method === 'POST' && /^\/v1\/command\/threads\/[0-9a-f-]+\/code-turn$/.test(request.url)) {
      const round = rounds.get(body.prompt_id) ?? 0; rounds.set(body.prompt_id, round + 1);
      try { return send(200, await script({ text: body.text, round, results: body.tool_results, body, calls })); }
      catch { return send(500, {}); }
    }
    return send(404, {});
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  return { url: `http://127.0.0.1:${server.address().port}`, calls, codeTurns: () => calls.filter(call => call.path.endsWith('/code-turn')),
    close: () => new Promise(resolve => server.close(resolve)) };
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? '').href) {
  const flag = name => { const index = process.argv.indexOf(name); return index > 0 ? process.argv[index + 1] : undefined; };
  const source = flag('--source'); const failing = new Set((flag('--fail') ?? '').split(',').filter(Boolean));
  const lock = JSON.parse(readFileSync(new URL('../../bench/tasks.lock.json', import.meta.url)));
  const taskFor = text => lock.tasks.find(task => task.files.join(' ') === filesIn(text).join(' '));
  const fake = await startFakeTank(solver((path, text) => {
    const task = taskFor(text); const example = join(source, task.dir, '.meta/example.py');
    if (failing.has(task.id)) return '# deliberately wrong\n';
    return task.files.length === 1 && existsSync(example) ? readFileSync(example, 'utf8') : null;
  }));
  process.stdout.write(fake.url + '\n');
}
