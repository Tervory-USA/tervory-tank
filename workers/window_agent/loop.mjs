// The CLI owns the agent loop. This adapter supplies the approved background IO.
import { readFile, writeFile } from 'node:fs/promises';
import { codeSession } from '/opt/tervory/cli/src/code-mode.mjs';
import { CodeFolder, splitDiff } from '/opt/tervory/cli/src/code-tools.mjs';
import { steeredSession } from './session.mjs';
const job = JSON.parse(await readFile('/run/secrets/job.json', 'utf8'));
let supplied = false;
const controller = new AbortController();
process.on('SIGTERM', () => controller.abort());
const worker = async (path, body, timeout = 30000) => {
  const response = await fetch(`${job.tank_url}/v1/window-agents/worker/${job.tenant_id}/${job.job_id}/${path}`, {
    method: 'POST', headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ lease: job.lease, ...body }), signal: AbortSignal.any([controller.signal, AbortSignal.timeout(timeout)]),
  });
  if (!response.ok) throw new Error('Session stopped');
  return response.json();
};
const io = {
  interactive: true, signal: controller.signal, write() {},
  async prompt(label) {
    if (label === '> ') {
      if (supplied) return null;
      supplied = true;
      return job.prompt + '\nComplete the repository changes. Do not commit, push, merge, or call product tools; the worker publishes the result.';
    }
    // The user authorised edits and bounded code tools by starting this task.
    if (label === 'Apply [y/N] ' || label === 'Run [y/N] ') return 'y';
    return 'n';
  },
};
const tank = {
  async json(path, body) {
    if (path === '/v1/command/threads') return { thread_id: job.thread_id };
    if (path !== `/v1/command/threads/${job.thread_id}/code-turn`) throw new Error('Background action refused');
    return worker('code-turn', { turn: body }, 180000);
  },
};
if (job.kind === 'session') {
  // A session: every edit and command waits for its owner (session.mjs).
  const steered = steeredSession({ job, post: worker, splitDiff, CodeFolder, signal: controller.signal });
  await codeSession(tank, '/work/repo', 'auto', steered.io, () => [], value => value, { createFolder: steered.createFolder });
  await writeFile('/work/publish.json', JSON.stringify({ publish: steered.state.publish, title: steered.state.title ?? '' }));
} else {
  await codeSession(tank, '/work/repo', 'auto', io, () => [], value => value);
}
