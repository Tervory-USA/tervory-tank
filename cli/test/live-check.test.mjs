import test from 'node:test';
import assert from 'node:assert/strict';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { fileURLToPath } from 'node:url';
import { fakeTank, liveCheck, PROMPT, settings } from '../scripts/live-check.mjs';

const token = 'tv1.us-east.' + '1'.repeat(32) + '.' + ('placeholder' + 'x'.repeat(43)).slice(0, 43);
const env = { OPLI_LIVE_CHECK_TOKEN: token, OPLI_LIVE_CHECK_REPO: 'founder/real-repo', OPLI_LIVE_CHECK_CREDENTIAL: 'github' };

test('live check: settings are named when missing and checked before any request', () => {
  assert.throws(() => settings({}), /Missing setting OPLI_LIVE_CHECK_TOKEN, OPLI_LIVE_CHECK_REPO, OPLI_LIVE_CHECK_CREDENTIAL\. The live check did not start\./);
  assert.throws(() => settings({ ...env, OPLI_LIVE_CHECK_TOKEN: 'tvr1.us-east.x' }), /not a personal CLI token/);
  for (const repo of ['founder', 'founder/repo.git', '../x', 'https://github.com/a/b']) assert.throws(() => settings({ ...env, OPLI_LIVE_CHECK_REPO: repo }), /owner\/repository/);
  assert.deepEqual(settings({ ...env, OPLI_LIVE_CHECK_TOKEN: token.replace('us-east', 'za') }).origin, 'https://za.tervory.com');
});

test('live check: opens a session on the named repo, accepts the change, ends without publish or merge', async () => {
  const fake = fakeTank({ token }); const lines = [];
  const result = await liveCheck({ env, fetch: fake.fetch, wait: async () => {}, log: line => lines.push(line) });
  assert.equal(result.status, 'done'); assert.equal(result.hunks, 1); assert.equal(result.cost, null);
  const [start] = fake.calls.filter(([method, path]) => method === 'POST' && path === 'sessions');
  assert.equal(start[2].repo, 'founder/real-repo'); assert.equal(start[2].credential_name, 'github'); assert.equal(start[2].prompt, PROMPT);
  assert.deepEqual(fake.calls.filter(([, path]) => path.endsWith('/messages')).map(([, , body]) => body.kind), ['end']);
  assert(!fake.calls.some(([, path]) => /merge|publish|pulls|labels/.test(path)));
  assert.deepEqual([...fake.jobs.values()][0].accepted, [0]);
  assert.match(lines.at(-1), /ended without a push or pull request\. AI was used; its cost is not recorded yet\./);
});

test('live check: a wrong token, a missing vault credential or a stuck session fails closed', async () => {
  await assert.rejects(liveCheck({ env, fetch: fakeTank({ token: token.replace('1', '2') }).fetch, wait: async () => {}, log() {} }), /HTTP 401/);
  await assert.rejects(liveCheck({ env: { ...env, OPLI_LIVE_CHECK_CREDENTIAL: 'other' }, fetch: fakeTank({ token }).fetch, wait: async () => {}, log() {} }), /not in the check account's vault/);
  const stuck = fakeTank({ token }); const original = stuck.fetch;
  const fetch = async (url, init) => (new URL(url).pathname.endsWith('/asks') && init.method === 'GET' ? Response.json([]) : original(url, init));
  await assert.rejects(liveCheck({ env, fetch, wait: async () => {}, log() {}, pollMs: 1, limitMs: 3 }), /Timed out waiting for the proposed change\./);
});

test('live check: the workflow\'s offline dry run passes', async () => {
  const script = fileURLToPath(new URL('../scripts/live-check.mjs', import.meta.url));
  const { stdout } = await promisify(execFile)(process.execPath, [script, '--dry-run'], { env: { PATH: process.env.PATH } });
  assert.match(stdout, /Dry run: Tank is an in-memory fake; nothing leaves this machine\./);
  assert.match(stdout, /Live check dry run passed\./);
});
