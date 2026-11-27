import { spawnSync } from 'node:child_process';
import { readdirSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../', import.meta.url));
const files = process.argv.includes('--benchmark') ? ['bench.test.mjs'] :
  readdirSync(new URL('../test/', import.meta.url)).filter(name => name.endsWith('.test.mjs')).sort();
// Windows exercises native refusal first, then executes this same acceptance file in WSL2.
const modules = files.map(name => 'test/' + (name === 'bench.test.mjs' && process.platform === 'win32' ? 'bench-windows.mjs' : name));
const result = spawnSync(process.execPath, ['--expose-gc', '--test', ...modules], {cwd: root, stdio: 'inherit'});
if (result.error) throw result.error;
process.exitCode = result.status ?? 1;
