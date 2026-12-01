// OPLI cloud session: the CLI's own agent loop, steered by its owner through Tank.
// Nothing is applied or run by itself. Each proposed edit is split into hunks and sent
// to Tank as an ask; only the hunks the owner accepts are applied. Each command waits
// for approval. Each new request is read from the session's inputs; "publish" ends the
// loop so the worker commits the accepted changes and opens a pull request.
// hunks() and selectedDiff() are the desktop panel's (tervory-window extension/src/session.mjs),
// so the browser and the desktop split the same diff into the same hunks.

export function hunks(file) {
  const lines = file.patch.split('\n'); const result = [];
  for (let i = 2; i < lines.length - 1;) {
    const match = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/.exec(lines[i]);
    if (!match) throw Error('Invalid diff');
    let end = i + 1;
    while (end < lines.length - 1 && !lines[end].startsWith('@@')) end++;
    result.push({ label: `${file.name}:${match[1]}`, start: Number(match[1]), oldCount: Number(match[2] ?? 1), newCount: Number(match[4] ?? 1), lines: lines.slice(i + 1, end) });
    i = end;
  }
  return result;
}

export function selectedDiff(files, selected) {
  let index = 0; let result = '';
  for (const file of files) {
    let body = ''; let offset = 0;
    for (const hunk of hunks(file)) {
      if (selected.has(index++)) {
        const newStart = hunk.start + offset + (hunk.oldCount === 0 ? 1 : 0) - (hunk.newCount === 0 ? 1 : 0);
        body += `@@ -${hunk.start},${hunk.oldCount} +${Math.max(0, newStart)},${hunk.newCount} @@\n${hunk.lines.join('\n')}\n`;
        offset += hunk.newCount - hunk.oldCount;
      }
    }
    if (body) result += file.patch.split('\n').slice(0, 2).join('\n') + '\n' + body;
  }
  return result;
}

export function editAsk(files) {
  let index = 0;
  return files.map(file => ({ name: file.name, hunks: hunks(file).map(hunk => ({ index: index++, label: hunk.label, diff: hunk.lines.join('\n') })) }));
}

const INSTRUCTION = '\nWork in the repository. Propose edits and commands; the owner approves each one. Do not commit, push, merge, or call product tools; the worker publishes the result.';

// post(path, body) calls /v1/window-agents/worker/<tenant>/<job>/<path> with the job lease.
export function steeredSession({ job, post, splitDiff, CodeFolder, signal, wait = ms => new Promise(done => setTimeout(done, ms)), pollMs = 1000 }) {
  const state = { publish: false, first: true };
  const until = async (path, body) => {
    while (!signal?.aborted) {
      const answer = await post(path, body);
      if (answer.pending === false) return answer;
      await wait(pollMs);
    }
    return null;
  };
  const ask = async body => {
    const { ask_id } = await post('ask', body);
    return until('answer', { ask_id });
  };
  const io = {
    interactive: true, signal, write() {},
    async prompt(label) {
      if (label === '> ') {
        if (state.first) { state.first = false; return job.prompt + INSTRUCTION; }
        const input = await until('input', {});
        if (!input) return null;
        if (input.kind === 'message') return input.text + INSTRUCTION;
        state.publish = input.kind === 'publish';
        state.title = input.text;
        return null;
      }
      // Every approval below is the owner's own answer; nothing else is approved.
      return 'n';
    },
  };
  const createFolder = async root => {
    const local = await CodeFolder.create(root); const tool = local.tool.bind(local);
    local.tool = async (request, toolIO, options) => {
      if (request.name === 'propose_edit') {
        const files = splitDiff(request.arguments.diff);
        const answer = await ask({ kind: 'edit', files: editAsk(files) });
        const patch = answer ? selectedDiff(files, new Set(answer.accept)) : '';
        if (!patch) return { applied: false };
        return tool({ name: 'propose_edit', arguments: { diff: patch } }, { ...toolIO, prompt: async () => signal?.aborted ? null : 'y' }, options);
      }
      if (request.name === 'run_command') {
        const answer = await ask({ kind: 'command', command: String(request.arguments.command ?? '') });
        if (!answer?.approve) return { ran: false };
        return tool(request, { ...toolIO, prompt: async () => signal?.aborted ? null : 'y' }, options);
      }
      return tool(request, toolIO, options);
    };
    return local;
  };
  return { io, createFolder, state };
}
