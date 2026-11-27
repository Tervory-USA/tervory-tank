import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { runBenchmark } from '../bench/bench.mjs';

test('Windows refuses unattended commands on the host before contacting either service', async () => {
  const unexpected = () => assert.fail('A provider was called on an unconfined host');
  await assert.rejects(runBenchmark({ env: {}, transport: unexpected, spawnCursor: unexpected }),
    /sandbox unavailable; refusing to run/);
});

test('all benchmark acceptance cases run under Bubblewrap on the Windows runner', () => {
  const cli = fileURLToPath(new URL('../', import.meta.url));
  execFileSync('wsl.exe', ['--distribution', 'Ubuntu', '--user', 'bench', '--cd', cli,
    '--exec', 'bash', 'scripts/test-bench-wsl.sh'], { stdio: 'inherit' });
});
