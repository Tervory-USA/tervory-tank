#!/usr/bin/env node
// node bench/run.mjs [--tasks N|id,id] [--arms opli,cursor] [--time-limit seconds] [--out results.json] [--summary file]
// Settings by name: TANK_API_KEY, TANK_URL, CURSOR_API_KEY, BENCH_SPEND_MAX_USD_PER_RUN, BENCH_TASKS, BENCH_CURSOR_BIN.
import { BenchError, runBenchmark, writeReport } from './bench.mjs';

const flags = {};
const argv = process.argv.slice(2);
for (let i = 0; i < argv.length; i += 2) {
  const name = argv[i]?.replace(/^--/, '');
  if (!['tasks', 'arms', 'time-limit', 'out', 'summary', 'lock'].includes(name) || !argv[i].startsWith('--') || argv[i + 1] === undefined || flags[name] !== undefined) {
    process.stderr.write('Invalid benchmark option.\n'); process.exit(1);
  }
  flags[name] = argv[i + 1];
}
try {
  const report = await runBenchmark({ flags, ...(flags.lock ? { lockPath: flags.lock } : {}) });
  await writeReport(report, flags.out, flags.summary);
  process.stdout.write(JSON.stringify(report.totals) + '\n');
} catch (error) {
  process.stderr.write(error instanceof BenchError ? error.message + '\n' : 'Benchmark failed.\n');
  process.exitCode = 1;
}
