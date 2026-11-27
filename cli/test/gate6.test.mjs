import test from 'node:test';
import assert from 'node:assert/strict';
import { run, receiptLines } from '../src/client.mjs';
import { safe } from '../src/client.mjs';
import { codeSession } from '../src/code-mode.mjs';
import { TerminalUI } from '../src/terminal.mjs';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { execFileSync } from 'node:child_process';

test('gate6 receipts show zero actual cost, the estimated paid default and missing prices without inventing savings', async () => {
  const base = { tokens_in: 0, tokens_out: 0, cost_usd: 0, baseline_cost_usd: .0024, saved_usd: .0024,
    ledger_id: 'fixture-receipt', baseline_basis: 'Estimated from the full prompt and answer at paid default prices frozen before this run.' };
  for (const row of [base, { ...base, model: 'code', baseline_model: 'fixture-default' }]) {
    const line = receiptLines({ rows: [row] })[0];
    assert.match(line, /cost 0 \|/); assert.match(line, /would have cost 0.0024/);
    assert.match(line, /Estimated from the full prompt and answer/); assert.match(line, /saved 0.0024/);
  }
  const pending = { ...base, baseline_cost_usd: null, saved_usd: null, baseline_setting: 'command.code.baseline_model' };
  const line = receiptLines({ rows: [pending] })[0];
  assert.match(line, /would have cost pending/); assert.match(line, /Missing setting: command.code.baseline_model/);
  assert.match(line, /saved pending/);
  assert.doesNotMatch(receiptLines({ rows: [{ ...pending, baseline_basis: '\x1b]52;c;injected\x07safe' }] })[0], /injected|\x1b/);
  let output = ''; let calls = 0;
  const token = 'tv1.us-east.' + '1'.repeat(32) + '.' + 'placeholder'.padEnd(43, 'x');
  const deps = { store: { get: async () => token }, io: { write: text => { output += text; } },
    transport: async (url, init) => {
      calls++; assert.equal(new URL(url).origin, 'https://app.tervory.com');
      assert.equal(init.headers.Authorization ?? init.headers.authorization, `Bearer ${token}`);
      return Response.json({ receipts: calls === 1 ? [] : [base] });
    } };
  await run(['receipts', 'fixture-thread'], deps);
  assert.match(output, /Receipts 0 \| cost —/); assert.match(output, /First action:/); assert.doesNotMatch(output, /0.0024/);
  await run(['receipts', 'fixture-thread'], deps);
  assert.match(output, /would have cost 0.0024/); assert.equal(calls, 2);
});

test('gate6 code sessions and headless results carry actual receipts and paid-default savings', async t => {
  const root = await mkdtemp(join(tmpdir(),'opli-savings-'));
  t.after(() => rm(root,{recursive:true,force:true})); execFileSync('git',['init','-q',root]);
  const row = { ledger_id:'fixture-ledger',tokens_in:0,tokens_out:0,cost_usd:0,baseline_cost_usd:.004,saved_usd:.004 };
  const tank = { json:async path => path.endsWith('/threads') ? {thread_id:'fixture-thread'}
    : {answer:'2',requests:[],turn:{model:'Auto',cost_usd:0},receipt:{rows:[row]}} };
  const createMCP = () => ({tools:async()=>[],close:async()=>{}});
  const prompts = ['count lines\na\nb','/exit']; const statuses = [];
  const result = await codeSession(tank,root,'auto',{interactive:true,write(){},prompt:async()=>prompts.shift(),status:value=>statuses.push(value)},receiptLines,safe,{createMCP});
  assert.equal(result.receipt.totals.cost_usd,0); assert.equal(result.receipt.totals.baseline_cost_usd,.004);
  assert.deepEqual(result.receipt.rows,[row]); assert(statuses.some(value => value.baseline_savings_usd === .004 && value.savings_usd === 0));
  let shown = ''; const ui = new TerminalUI({write:text=>{shown+=text;},plain:true,columns:()=>24});
  ui.status(statuses.at(-1)); assert(shown.replaceAll('\n','').includes('saved vs paid default $0.004'));
  const headless = await codeSession(tank,root,'auto',{write(){},prompt:async()=>assert.fail('Headless must not ask')},receiptLines,safe,{task:'count lines\na\nb',headless:true,createMCP});
  assert.equal(headless.receipt.rows[0].ledger_id,'fixture-ledger'); assert.equal(headless.receipt.totals.saved_usd,.004);
});
