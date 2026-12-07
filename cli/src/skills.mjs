// Agent Skills folders in the project: .tervory/skills/<folder>/SKILL.md. Skala's export
// (tank/skala_export.py) writes the Tervory level into metadata.tervory-level.
// Levels: tervory-skala docs/SKILL-LEVELS.md.
export const LEVELS = { L0: 'Draft', L1: 'Checked', L2: 'Shadow-proven', L3: 'Code-first' };
const SKILL_PATH = /^\.tervory\/skills\/([A-Za-z0-9][A-Za-z0-9._-]{0,63})\/SKILL\.md$/;
const MAX_SKILLS = 50;

const scalar = text => {
  const value = text.trim();
  if (/^".*"$/.test(value)) { try { return JSON.parse(value); } catch { return null; } }
  if (/^'.*'$/.test(value)) return value.slice(1, -1).replaceAll("''", "'");
  return value;
};

// The export writes flat keys plus one nested metadata map; nothing else is read.
export function frontMatter(text) {
  const match = /^---\r?\n([\s\S]*?)\r?\n---\r?\n?([\s\S]*)$/.exec(text);
  if (!match) return { fields: {}, metadata: {}, body: text };
  const fields = {}, metadata = {}; let nested = null;
  for (const line of match[1].split(/\r?\n/)) {
    if (!line.trim() || line.trimStart().startsWith('#')) continue;
    const top = /^([A-Za-z][\w-]*):\s*(.*)$/.exec(line);
    const inner = /^ {2}([A-Za-z][\w-]*):\s*(.*)$/.exec(line);
    if (top) { nested = top[2] === '' ? top[1] : null; if (!nested) fields[top[1]] = scalar(top[2]); }
    else if (inner && nested === 'metadata') metadata[inner[1]] = scalar(inner[2]);
  }
  return { fields, metadata, body: match[2] };
}

export const levelLabel = level => LEVELS[level] ? `${level} ${LEVELS[level]}` : 'No level';

export async function loadSkills(local) {
  const { files } = await local.files();
  const skills = [];
  for (const path of files) {
    const match = SKILL_PATH.exec(path);
    if (!match) continue;
    let file;
    try { file = await local.read(path); } catch { continue; }
    if (!file.exists) continue;
    const { fields, metadata, body } = frontMatter(file.text);
    const name = typeof fields.name === 'string' && /^[a-z0-9][a-z0-9-]{0,63}$/.test(fields.name) ? fields.name : match[1].toLowerCase();
    const level = typeof metadata['tervory-level'] === 'string' && LEVELS[metadata['tervory-level']] ? metadata['tervory-level'] : null;
    skills.push({ name, path, level, description: typeof fields.description === 'string' ? fields.description : '', body: body.trim() });
    if (skills.length === MAX_SKILLS) break;
  }
  return skills.sort((a, b) => a.name.localeCompare(b.name));
}

// A skill in use reaches Tank as project data, like AGENTS.md.
export const skillEntry = skill => ({ kind: 'project', content:
  `Skill ${skill.name} (${levelLabel(skill.level)}) from ${skill.path}:\n${skill.body}` });
