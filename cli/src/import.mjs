import { createHash } from 'node:crypto';
import { open } from 'node:fs/promises';
import { setTimeout as delay } from 'node:timers/promises';

const BASE = '/v1/command/imports';
const BLOCK = 1024 * 1024;
const categories = ['conversations', 'files', 'projects', 'instructions', 'memories'];
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const sources = new Set(['auto','chatgpt','claude','gemini','copilot','grok']);

function progress(io, job) {
  io.write(`Import ${job.id} · ${job.state} · ${job.received}/${job.bytes} bytes · ${job.processed ?? 0} records\n`);
}

export async function assistantImport(argv, tank, io, safe, poll = delay) {
  if (argv.length === 1 && argv[0] === 'status') {
    const jobs = await tank.json(BASE + '/status');
    for (const job of jobs) progress(io, job);
    return jobs;
  }
  if (argv.length === 2 && argv[0] === 'delete' && uuid.test(argv[1])) {
    const result = await tank.json(BASE + '/' + argv[1], {}, 'DELETE');
    io.write(`Import ${result.id} · ${result.state}\n`);
    return result;
  }
  const args = [...argv];
  let yes = false, source = 'auto', path, selection = Object.fromEntries(categories.map(key => [key,null]));
  while (args.length) {
    const arg = args.shift();
    if (arg === '--yes') yes = true;
    else if (arg === '--source' && sources.has(args[0])) source = args.shift();
    else if (arg === '--only' && args.length) {
      const kinds = args.shift().split(',');
      if (!kinds.every(kind => categories.includes(kind))) throw new Error('Invalid import selection.');
      selection = Object.fromEntries(kinds.map(key => [key,null]));
    } else if (!path && !arg.startsWith('--') && !['delete','status'].includes(arg)) path = arg;
    else throw new Error('Invalid import arguments.');
  }
  if (!path) throw new Error('Invalid import arguments.');
  const file = await open(path, 'r');
  let id;
  try {
    const stats = await file.stat();
    if (!stats.isFile() || !stats.size) throw new Error('Invalid import archive.');
    if (stats.size > 8 * 1024 ** 3) throw new Error('Archive exceeds the 8 GiB upload limit.');
    const hash = createHash('sha256');
    for await (const data of file.createReadStream({autoClose:false,start:0})) hash.update(data);
    const started = await tank.json(BASE + '/upload', {source, bytes:stats.size, sha256:hash.digest('hex')});
    id = started.id;
    if (!uuid.test(id)) throw new Error('Invalid import identifier.');
    let offset = started.received;
    const chunk = Buffer.alloc(BLOCK);
    while (offset < stats.size) {
      const length = Math.min(BLOCK, stats.size-offset);
      let read = 0;
      while (read < length) {
        const {bytesRead} = await file.read(chunk,read,length-read,offset+read);
        if (!bytesRead) throw new Error('Invalid import file size.');
        read += bytesRead;
      }
      const data = chunk.subarray(0,length);
      const result = await tank.json(`${BASE}/${id}/upload`, {
        position:offset, sha256:createHash('sha256').update(data).digest('hex'), data:data.toString('base64'),
      });
      if (!Number.isSafeInteger(result.received) || result.received < offset+length || result.received > stats.size) throw new Error('Invalid import offset.');
      offset = result.received;
    }
  } finally { await file.close(); }
  let preview;
  for (;;) {
    preview = await tank.json(`${BASE}/${id}/preview`);
    if (preview.state === 'failed') throw new Error(`Invalid import archive. ${safe(preview.reason ?? '')}`);
    if (['complete','confirmed'].includes(preview.state)) break;
    if (preview.state === 'preview') {
      io.write(['conversations','messages','projects','files','instructions','memories'].map(key => `${key}: ${preview.preview.counts[key]}`).join(' · ') + '\n');
      io.write(`Date range: ${preview.preview.date_range.map(t => t == null ? '—' : new Date(t*1000).toISOString()).join(' – ')}\n`);
      for (const item of preview.preview.largest) io.write(`Largest: ${safe(item.name)} · ${item.bytes} bytes\n`);
      for (const item of preview.preview.unread) io.write(`Unread: ${safe(item.name)} · ${safe(item.reason)}\n`);
      if (!yes && (!io.interactive || (await io.prompt('Confirm import [y/N] '))?.trim().toLowerCase() !== 'y')) return preview;
      await tank.json(`${BASE}/${id}/confirm`, {selection});
      break;
    }
    if (preview.state !== 'uploaded') throw new Error('Invalid import state.');
    await poll(1000, undefined, {signal:io.signal});
  }
  let previous;
  for (;;) {
    const job = await tank.json(`${BASE}/${id}/status`);
    const key = job.state + ':' + job.processed;
    if (key !== previous) progress(io,job);
    if (job.state === 'complete') return job;
    if (job.state !== 'confirmed') throw new Error('Invalid import state.');
    previous = key;
    await poll(1000, undefined, {signal:io.signal});
  }
}
