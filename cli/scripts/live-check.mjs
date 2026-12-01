#!/usr/bin/env node
// OPLI live check (founder brief, 30 Nov 2026, Stage 2, rule 5). Run by hand from the
// live-check workflow in the production environment, the day the servers are up:
// sign in as the check account, open a real repository named by settings in an OPLI
// cloud session, ask for one small change, accept it, then END the session, which pushes
// nothing and opens no pull request. It never publishes or merges.
//
// Settings, by name only:
//   OPLI_LIVE_CHECK_TOKEN       the check account's personal CLI token (Actions secret)
//   OPLI_LIVE_CHECK_REPO        owner/repository of a real repository (Actions variable)
//   OPLI_LIVE_CHECK_CREDENTIAL  name of the GitHub credential in that account's vault (Actions variable)
// --dry-run runs the same steps against an in-memory fake of Tank's routes (no network).
import { randomUUID } from 'node:crypto';
import { fileURLToPath } from 'node:url';

export const SETTINGS = ['OPLI_LIVE_CHECK_TOKEN', 'OPLI_LIVE_CHECK_REPO', 'OPLI_LIVE_CHECK_CREDENTIAL'];
const ORIGINS = { 'us-east': 'https://app.tervory.com', za: 'https://za.tervory.com' };
export const PROMPT = 'Propose one small change: add a single line "OPLI live check" at the end of the README. Change nothing else.';

export function settings(env) {
  const missing = SETTINGS.filter(name => !String(env[name] ?? '').trim());
  if (missing.length) throw new Error(`Missing setting ${missing.join(', ')}. The live check did not start.`);
  const token = env.OPLI_LIVE_CHECK_TOKEN.trim();
  const region = /^tv1\.(us-east|za)\.[0-9a-f]{32}\.[A-Za-z0-9_-]{43}$/.exec(token)?.[1];
  if (!region) throw new Error('OPLI_LIVE_CHECK_TOKEN is not a personal CLI token. The live check did not start.');
  const repo = env.OPLI_LIVE_CHECK_REPO.trim();
  if (!/^[A-Za-z0-9][A-Za-z0-9-]*\/[A-Za-z0-9_][A-Za-z0-9_.-]*$/.test(repo) || repo.endsWith('.git')) {
    throw new Error('OPLI_LIVE_CHECK_REPO must be owner/repository. The live check did not start.');
  }
  return { token, region, origin: ORIGINS[region], repo, credential: env.OPLI_LIVE_CHECK_CREDENTIAL.trim() };
}

export async function liveCheck({ env = process.env, fetch = globalThis.fetch, wait = ms => new Promise(done => setTimeout(done, ms)),
  log = line => console.log(line), pollMs = 5000, limitMs = 20 * 60 * 1000 } = {}) {
  const s = settings(env);
  const call = async (method, path, body) => {
    const response = await fetch(`${s.origin}/v1/command/window-agents/${path}`, {
      method, redirect: 'error', signal: AbortSignal.timeout(60000),
      headers: { Authorization: 'Bearer ' + s.token, ...(body ? { 'Content-Type': 'application/json' } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    if (!response.ok) throw new Error(`${method} ${path.replace(/[0-9a-f-]{36}/g, '<id>')} answered HTTP ${response.status}.`);
    return response.json();
  };
  const until = async (what, read) => {
    for (let spent = 0; spent <= limitMs; spent += pollMs) {
      const value = await read();
      if (value) return value;
      await wait(pollMs);
    }
    throw new Error(`Timed out waiting for ${what}.`);
  };
  log(`Signed in on ${s.region} as the check account.`);
  const names = await call('GET', 'vault/github');
  if (!Array.isArray(names) || !names.includes(s.credential)) throw new Error('OPLI_LIVE_CHECK_CREDENTIAL is not in the check account\'s vault.');
  const { job_id: job } = await call('POST', 'sessions', { repo: s.repo, credential_name: s.credential, prompt: PROMPT, request_id: randomUUID() });
  log(`Session ${job} opened on ${s.repo}.`);
  const ask = await until('the proposed change', async () => (await call('GET', `jobs/${job}/asks`)).find(item => item.kind === 'edit'));
  const hunks = ask.files.flatMap(file => file.hunks.map(hunk => hunk.index));
  if (!hunks.length) throw new Error('The proposed change has no hunks.');
  log(`Change proposed: ${ask.files.length} file(s), ${hunks.length} hunk(s).`);
  await call('POST', `jobs/${job}/asks/${ask.ask_id}`, { accept: hunks });
  // End, never publish: nothing is pushed and no pull request is opened or merged.
  await call('POST', `jobs/${job}/messages`, { kind: 'end', text: '', request_id: randomUUID() });
  const finished = await until('the session to finish', async () => {
    const found = (await call('GET', 'jobs')).find(item => item.job_id === job);
    return found && !['queued', 'running'].includes(found.status) ? found : null;
  });
  if (finished.status !== 'done') throw new Error(`The session finished as ${finished.status}.`);
  const receipt = await call('GET', `jobs/${job}/receipt`);
  const cost = receipt.totals?.cost_usd;
  log(`Session ended without a push or pull request. ${typeof cost === 'number' ? `Recorded cost $${cost}.` : 'AI was used; its cost is not recorded yet.'}`);
  return { job, hunks: hunks.length, status: finished.status, cost: typeof cost === 'number' ? cost : null };
}

// The same steps against an in-memory fake of Tank's routes. Every request is recorded,
// and anything outside the session's own routes (publish, merge, other jobs) fails.
export function fakeTank({ origin = ORIGINS['us-east'], token } = {}) {
  const calls = []; const jobs = new Map();
  const fetch = async (url, init) => {
    const parsed = new URL(url);
    if (parsed.origin !== origin || !parsed.pathname.startsWith('/v1/command/window-agents/')) throw new Error('Unexpected host or route ' + url);
    if (init.headers.Authorization !== 'Bearer ' + token) return new Response('', { status: 401 });
    const path = parsed.pathname.slice('/v1/command/window-agents/'.length); const body = init.body ? JSON.parse(init.body) : undefined;
    calls.push([init.method, path, body]);
    const json = value => Response.json(value);
    if (init.method === 'GET' && path === 'vault/github') return json(['github']);
    if (init.method === 'POST' && path === 'sessions') {
      jobs.set(body.request_id, { job_id: body.request_id, status: 'running', asks: [{ ask_id: randomUUID(), kind: 'edit', files: [{ name: 'README.md', hunks: [{ index: 0, label: 'README.md:9', diff: '+OPLI live check' }] }] }] });
      return json({ job_id: body.request_id });
    }
    const [, id, rest, askId] = /^jobs\/([0-9a-f-]{36})\/(asks|messages|receipt)(?:\/([0-9a-f-]{36}))?$/.exec(path) ?? [];
    const job = jobs.get(id);
    if (init.method === 'GET' && path === 'jobs') return json([...jobs.values()].map(({ job_id, status }) => ({ job_id, status, kind: 'session' })));
    if (!job) return new Response('', { status: 404 });
    if (init.method === 'GET' && rest === 'asks' && !askId) return json(job.asks);
    if (init.method === 'POST' && rest === 'asks' && askId) { job.asks = job.asks.filter(a => a.ask_id !== askId); job.accepted = body.accept; return json({ ask_id: askId, accept: body.accept }); }
    if (init.method === 'POST' && rest === 'messages') {
      if (body.kind !== 'end') throw new Error('The live check must end the session, never ' + body.kind);
      job.status = 'done'; return json({ input_id: body.request_id });
    }
    if (init.method === 'GET' && rest === 'receipt') return json({ thread_id: randomUUID(), rows: [], totals: { cost_usd: null }, status: 'pending' });
    throw new Error('Unexpected route ' + init.method + ' ' + path);
  };
  return { fetch, calls, jobs };
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  const dry = process.argv.includes('--dry-run');
  const token = 'tv1.us-east.' + '0'.repeat(32) + '.' + ('placeholder' + 'x'.repeat(43)).slice(0, 43);
  const env = dry ? { OPLI_LIVE_CHECK_TOKEN: token, OPLI_LIVE_CHECK_REPO: 'tervory-check/dry-run', OPLI_LIVE_CHECK_CREDENTIAL: 'github' } : process.env;
  const fake = dry ? fakeTank({ token }) : null;
  try {
    if (dry) console.log('Dry run: Tank is an in-memory fake; nothing leaves this machine.');
    await liveCheck({ env, ...(fake ? { fetch: fake.fetch, wait: async () => {} } : {}) });
    console.log(dry ? 'Live check dry run passed.' : 'Live check passed.');
  } catch (error) { console.error(error.message); process.exitCode = 1; }
}
