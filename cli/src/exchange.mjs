import { open } from 'node:fs/promises';
import { extname } from 'node:path';

const root = '/v1/command/exchange';
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function options(input) {
  const positional = [], flags = {};
  for (let i = 0; i < input.length; i++) {
    const key = input[i];
    if (!key.startsWith('--')) positional.push(key);
    else if (!['--format','--filter','--mapping','--job'].includes(key) || flags[key] || !input[i + 1]) {
      throw new Error('Invalid exchange option.');
    } else flags[key] = input[++i];
  }
  return { positional, flags };
}

export async function exchange(argv, tank, io) {
  const [cmd, ...input] = argv;
  const { positional: [kind, file, ...extra], flags } = options(input);
  if (!/^[a-z][a-z0-9-]*$/.test(kind ?? '') || extra.length) throw new Error('Invalid data kind.');
  if (cmd === 'export') {
    if (file || flags['--mapping'] || flags['--job']) throw new Error('Invalid export options.');
    const format = flags['--format'] ?? 'csv';
    const filters = JSON.parse(flags['--filter'] ?? '{}');
    const res = await tank.request(root + '/exports/' + kind, { format, filters });
    if (!res.ok) throw new Error('Export failed.');
    for await (const bytes of res.body) await io.writeBytes(bytes);
    return;
  }
  if (!file || flags['--filter']) throw new Error('Invalid import options.');
  const format = flags['--format'] ?? extname(file).slice(1).toLowerCase();
  if (!['csv','xlsx','json','vcf'].includes(format)) throw new Error('Invalid file format.');
  if (flags['--job'] && !uuid.test(flags['--job'])) throw new Error('Invalid import ID.');
  const handle = await open(file, 'r');
  let job;
  try {
    const size = (await handle.stat()).size;
    job = flags['--job'] ?? (await tank.json(root + '/imports', { kind, size, format })).id;
    if (!uuid.test(job)) throw new Error('Invalid import ID.');
    io.write(JSON.stringify({ id: job }) + '\n');
    const path = root + '/imports/' + job;
    const status = await tank.json(path);
    if (status.kind !== kind || status.size !== size || status.format !== format) throw new Error('Invalid import file.');
    if (['uploading','preview'].includes(status.state)) {
      let offset = 0;
      for await (const chunk of handle.createReadStream({ highWaterMark: 512 * 1024, autoClose: false })) {
        await tank.json(path + '/chunks', { offset, contents: chunk.toString('base64') });
        offset += chunk.length;
      }
    }
    if (!['uploading','preview'].includes(status.state)) {
      io.write(JSON.stringify(status) + '\n');
      return;
    }
    const preview = await tank.json(path + '/preview', flags['--mapping'] ? { mapping: JSON.parse(flags['--mapping']) } : {});
    io.write(JSON.stringify(preview) + '\n');
    if (io.interactive && (await io.prompt('Confirm import? [y/N] '))?.trim().toLowerCase() === 'y') {
      io.write(JSON.stringify(await tank.json(path + '/confirm', { version: preview.version })) + '\n');
    }
  } finally {
    await handle.close();
  }
}
