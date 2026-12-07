import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtemp, mkdir, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { CodeFolder } from '../src/code-tools.mjs';
import { gitSlash } from '../src/code-git.mjs';
import { codeSession } from '../src/code-mode.mjs';
import { frontMatter, levelLabel, loadSkills } from '../src/skills.mjs';

function output(answers = []) {
  return { interactive: true, text: '', prompts: [], write(text) { this.text += text; }, async prompt(label) { this.prompts.push(label); return answers.shift() ?? null; } };
}
async function project(t) {
  const root = await mkdtemp(join(tmpdir(), 'opli-skills-'));
  t.after(() => rm(root, { recursive: true, force: true }));
  execFileSync('git', ['init', '-q', root]);
  execFileSync('git', ['-C', root, 'remote', 'add', 'origin', 'https://github.com/Tervory-AI/example.git']);
  return root;
}
// Front matter as tank/skala_export.py writes it (yaml.safe_dump, sort_keys=False).
const exported = (name, level, description = 'Works out sales tax.') => `---\nname: ${name}\ndescription: ${description}\nmetadata:\n  tervory-skill: tax.sales_use\n  tervory-version: 1.0.0\n  tervory-level: ${level}\n---\n# ${name}\n\nUse the rate table.\n`;

test('skill levels come from the exported SKILL.md metadata and use Skala\'s names', async t => {
  assert.deepEqual(['L0', 'L1', 'L2', 'L3', 'L9', null].map(levelLabel), ['L0 Draft', 'L1 Checked', 'L2 Shadow-proven', 'L3 Code-first', 'No level', 'No level']);
  const parsed = frontMatter(exported('tax-sales-use', 'L2'));
  assert.equal(parsed.fields.name, 'tax-sales-use');
  assert.equal(parsed.metadata['tervory-level'], 'L2');
  assert.match(parsed.body, /Use the rate table/);
  assert.equal(frontMatter('---\nname: "quoted: name"\n---\nBody').fields.name, 'quoted: name');
  const root = await project(t);
  for (const [folder, text] of [['tax-sales-use', exported('tax-sales-use', 'L2')], ['draft', exported('draft', 'L0', "'It''s new.'")], ['plain', 'No front matter.']]) {
    await mkdir(join(root, '.tervory/skills', folder), { recursive: true });
    await writeFile(join(root, '.tervory/skills', folder, 'SKILL.md'), text);
  }
  await mkdir(join(root, 'skills/elsewhere'), { recursive: true });
  await writeFile(join(root, 'skills/elsewhere/SKILL.md'), exported('elsewhere', 'L3'));
  const skills = await loadSkills(await CodeFolder.create(root));
  assert.deepEqual(skills.map(skill => [skill.name, skill.level, skill.description]),
    [['draft', 'L0', "It's new."], ['plain', null, ''], ['tax-sales-use', 'L2', 'Works out sales tax.']]);
});

test('/skills lists levels and /skill sends the chosen skill to Tank as project data', async t => {
  const root = await project(t);
  await mkdir(join(root, '.tervory/skills/tax-sales-use'), { recursive: true });
  await writeFile(join(root, '.tervory/skills/tax-sales-use/SKILL.md'), exported('tax-sales-use', 'L2'));
  const bodies = [];
  const tank = { json: async (path, body) => {
    if (path.endsWith('/threads')) return { thread_id: 'placeholder-thread' };
    bodies.push(body); return { answer: 'Done.', requests: [], receipt: { rows: [] }, turn: { model: 'Auto', cost_usd: 0 } };
  } };
  const io = output(['/skills', '/skill missing', '/skill tax-sales-use', 'What is the rate?', '/skill none', 'And now?', '/exit']);
  await codeSession(tank, root, 'auto', io, () => [], text => text);
  assert.match(io.text, /tax-sales-use \| L2 Shadow-proven \| Works out sales tax\./);
  assert.match(io.text, /Skill not found\. Use \/skills to list them\./);
  assert.match(io.text, /Skill tax-sales-use in use \(L2 Shadow-proven\)/);
  assert.equal(bodies.length, 2);
  const skill = bodies[0].history.find(item => item.kind === 'project');
  assert.match(skill.content, /^Skill tax-sales-use \(L2 Shadow-proven\) from \.tervory\/skills\/tax-sales-use\/SKILL\.md:\n# tax-sales-use/);
  assert(!bodies[1].history.some(item => item.content.startsWith('Skill ')), '/skill none stops sending it');
});

test('/merge refuses unless Tank allows it, then needs the typed number and merges the head that was shown', async t => {
  const root = await project(t); const local = await CodeFolder.create(root);
  const head = 'a'.repeat(40); const calls = [];
  const process = async (command, args) => {
    calls.push([command, ...args]);
    if (args[0] === 'pr' && args[1] === 'view') return JSON.stringify({ number: 12, title: 'Add limits', state: 'OPEN', headRefName: 'claude/limits', baseRefName: 'main', headRefOid: head, mergeStateStatus: 'CLEAN', url: 'https://github.com/Tervory-AI/example/pull/12' });
    return '';
  };
  // Off (the default), not the founder, or Tank unreachable: nothing runs.
  for (const mergeAllowed of [undefined, async () => ({ allowed: false }), async () => { throw new Error('offline'); }]) {
    const io = output(['12']);
    await gitSlash('/merge', '12', local, io, 'ask', { process, ...(mergeAllowed ? { mergeAllowed } : {}) });
    assert.match(io.text, /Merge from OPLI is off\. Nothing was merged\./);
  }
  assert.deepEqual(calls, []);
  const allowed = async () => ({ allowed: true });
  const usage = output();
  await gitSlash('/merge', '', local, usage, 'ask', { process, mergeAllowed: allowed });
  assert.match(usage.text, /Use \/merge <pull request number>/);
  await assert.rejects(gitSlash('/merge', '12', local, output(['12']), 'plan', { process, mergeAllowed: allowed }), /Code Git refused/);
  const wrong = output(['13']);
  await gitSlash('/merge', '12', local, wrong, 'ask', { process, mergeAllowed: allowed });
  assert.deepEqual(wrong.prompts, ['Type 12 to merge: ']);
  assert.match(wrong.text, /#12 Add limits\nclaude\/limits into main\nMerge state: CLEAN/);
  assert.match(wrong.text, /Not merged\./);
  assert(!calls.some(call => call[2] === 'merge'));
  const right = output(['12']);
  await gitSlash('/merge', '12', local, right, 'auto-edit', { process, mergeAllowed: allowed });
  assert.deepEqual(calls.at(-1), ['gh', 'pr', 'merge', '12', '--merge', '--match-head-commit', head]);
  assert.match(right.text, /Merged pull request 12\./);
  const closed = output(['12']);
  await gitSlash('/merge', '12', local, closed, 'ask', { process: async (command, args) => args[1] === 'view' ? JSON.stringify({ number: 12, state: 'MERGED', headRefOid: head }) : '', mergeAllowed: allowed });
  assert.match(closed.text, /Pull request 12 is not open\. Nothing was merged\./);
  assert.deepEqual(closed.prompts, []);
});
