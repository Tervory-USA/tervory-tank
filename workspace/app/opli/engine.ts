// OPLI in the browser (founder, 14 Dec 2026): the CLI's code-mode tools, run against a GitHub
// repository instead of a local folder. Pure functions only, so tests can load this file alone.
// Same limits and refusals as cli/src/code-tools.mjs; Tank's code-turn is unchanged.

export const LIMITS = Object.freeze({ files: 2000, fileBytes: 200_000, matches: 200, rounds: 32 });

// Parity with cli/src/code-tools.mjs LIVE: nothing secret-shaped is sent to a model.
const LIVE = [
  /-----BEGIN (?:RSA |OPENSSH |EC |DSA |PGP )?PRIVATE KEY-----/,
  /\bAKIA[0-9A-Z]{16}\b/, /\bghp_[A-Za-z0-9]{20,}\b/, /\bgithub_pat_[A-Za-z0-9_]{20,}\b/,
  /\bxox[baprs]-[A-Za-z0-9-]{10,}/, /\bsk-ant-[A-Za-z0-9_\-]{10,}/,
  /(?<![A-Za-z0-9_])sk-[A-Za-z0-9]{20,}/,
  /\b(?:sk|pk|rk)_live_[A-Za-z0-9]{8,}/, /\bAIza[0-9A-Za-z0-9_\-]{30,}/,
  /\beyJ[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}/,
  /(?:^|[^A-Za-z0-9])(?:aws_secret_access_key|api[_-]?key|secret[_-]?key|client[_-]?secret|password|passwd|access[_-]?token|auth[_-]?token)['"]?\s*[:=]\s*['"]?[^\s'"#]{12,}/i,
  /tv[rd]?1\.(?:us-east|za)\.[A-Za-z0-9_.-]+/,
];

export function redactSecrets(value: string): string {
  return String(value)
    .replace(/-----BEGIN ((?:RSA |OPENSSH |EC |DSA |PGP )?PRIVATE KEY)-----[\s\S]*?(?:-----END \1-----|$)/g, "[redacted]")
    .split("\n").map(line => LIVE.some(pattern => pattern.test(line)) ? "[redacted]" : line).join("\n");
}

export function secretPath(path: string): boolean {
  return path.split(/[\\/]/).some(part => [".git", ".ssh", "keychains", "keyrings"].includes(part.toLowerCase())
    || /^\.env/i.test(part) || /^id_/i.test(part) || /\.(pem|key)$/i.test(part));
}

export function validPath(path: unknown): path is string {
  return typeof path === "string" && path.length > 0 && path.length <= 500 && !path.startsWith("/")
    && !path.split("/").some(part => part === "" || part === "." || part === "..") && !/[\x00-\x1f\\]/.test(path);
}

export class Refused extends Error { constructor(message = "Code tool refused.") { super(message); } }

export type FilePatch = { name: string; creating: boolean; patch: string };

/** Split a unified diff into per-file patches (cli splitDiff rules). */
export function splitDiff(patch: string): FilePatch[] {
  const lines = patch.split("\n"); const result: FilePatch[] = []; let i = 0;
  if (lines.at(-1) !== "") { lines.push(""); }
  while (i < lines.length - 1) {
    const start = i;
    const old = /^--- (a\/(.+)|\/dev\/null)$/.exec(lines[i++]);
    const next = /^\+\+\+ b\/(.+)$/.exec(lines[i++] ?? "");
    if (!old || !next || (old[2] && old[2] !== next[1])) throw new Refused("The edit is not a unified diff.");
    let hunks = 0;
    while (i < lines.length && lines[i].startsWith("@@")) {
      const header = /^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@.*$/.exec(lines[i++]);
      if (!header) throw new Refused("The edit has a broken hunk header.");
      let before = header[1] === undefined ? 1 : Number(header[1]);
      let after = header[2] === undefined ? 1 : Number(header[2]);
      while (before > 0 || after > 0) {
        const line = lines[i++];
        if (line === undefined) throw new Refused("The edit ends inside a hunk.");
        if (line.startsWith(" ") || line === "") { before--; after--; }
        else if (line.startsWith("-")) before--;
        else if (line.startsWith("+")) after--;
        else if (line !== "\\ No newline at end of file") throw new Refused("The edit has a line outside its hunk.");
        if (before < 0 || after < 0) throw new Refused("The edit's hunk counts are wrong.");
      }
      if (lines[i] === "\\ No newline at end of file") i++;
      hunks++;
    }
    if (!hunks) throw new Refused("The edit has no hunks.");
    if (!validPath(next[1]) || secretPath(next[1])) throw new Refused("That path can't be edited.");
    result.push({ name: next[1], creating: !old[2], patch: lines.slice(start, i).join("\n") + "\n" });
    if (result.length > 20) throw new Refused("An edit touches at most 20 files.");
  }
  if (!result.length) throw new Refused("The edit is empty.");
  return result;
}

export type Hunk = { oldStart: number; text: string; lines: string[] };

export function splitHunks(patch: string): { header: string; hunks: Hunk[] } {
  const lines = patch.split("\n"); const header = lines.slice(0, 2).join("\n") + "\n"; const hunks: Hunk[] = [];
  for (const line of lines.slice(2, -1)) {
    if (line.startsWith("@@")) {
      const start = Number(/^@@ -(\d+)/.exec(line)?.[1] ?? "1");
      hunks.push({ oldStart: start, text: line + "\n", lines: [] });
    } else if (hunks.length) {
      hunks[hunks.length - 1].text += line + "\n";
      hunks[hunks.length - 1].lines.push(line);
    }
  }
  return { header, hunks };
}

function sameLine(a: string | undefined, b: string): boolean {
  return a !== undefined && (a === b || a.trimEnd() === b.trimEnd());
}

/** Apply the chosen hunks of one file's patch. Exact context, searched near the stated line. */
export function applyHunks(before: string, hunks: Hunk[]): string {
  const hadNewline = before === "" || before.endsWith("\n");
  const source = before === "" ? [] : (hadNewline ? before.slice(0, -1) : before).split("\n");
  const out: string[] = []; let cursor = 0; let endsWithoutNewline = !hadNewline && before !== "";
  for (const hunk of [...hunks].sort((a, b) => a.oldStart - b.oldStart)) {
    const old = hunk.lines.filter(line => !line.startsWith("+") && !line.startsWith("\\")).map(line => line.slice(1));
    const replacement = hunk.lines.filter(line => !line.startsWith("-") && !line.startsWith("\\")).map(line => line.slice(1));
    const expected = Math.max(0, hunk.oldStart - 1);
    const fits = (at: number) => at >= cursor && at + old.length <= source.length && old.every((line, k) => sameLine(source[at + k], line));
    let at = -1;
    for (let distance = 0; distance <= Math.max(source.length, 1); distance++) {
      if (fits(expected + distance)) { at = expected + distance; break; }
      if (distance && fits(expected - distance)) { at = expected - distance; break; }
    }
    // A pure insertion (-N,0) goes after line N.
    if (old.length === 0) at = Math.min(Math.max(hunk.oldStart, cursor), source.length);
    if (at < 0) throw new Refused("The edit's context does not match the file. Read it again first.");
    out.push(...source.slice(cursor, at), ...replacement);
    cursor = at + old.length;
    if (hunk.lines.at(-1) === "\\ No newline at end of file" && hunk.lines.at(-2)?.startsWith("+")) endsWithoutNewline = true;
    else if (cursor >= source.length && replacement.length) endsWithoutNewline = false;
  }
  out.push(...source.slice(cursor));
  if (!out.length) return "";
  return out.join("\n") + (endsWithoutNewline ? "" : "\n");
}

export type TreeEntry = { path: string; sha: string; size: number; mode: string };

/** The repository as the agent sees it: the base tree plus edits accepted in this session. */
export class Workspace {
  base = new Map<string, TreeEntry>();
  changed = new Map<string, string | null>(); // path -> new text, or null when deleted
  patches = new Map<string, string[]>();
  truncated: boolean;
  constructor(entries: TreeEntry[] = [], truncated = false) {
    this.truncated = truncated;
    for (const entry of entries) this.base.set(entry.path, entry);
  }
  files(): { files: string[]; truncated: boolean } {
    const names = new Set<string>();
    for (const path of this.base.keys()) if (this.changed.get(path) !== null) names.add(path);
    for (const [path, text] of this.changed) if (text !== null) names.add(path);
    const visible = [...names].filter(path => !secretPath(path)).sort();
    return { files: visible.slice(0, LIMITS.files), truncated: this.truncated || visible.length > LIMITS.files };
  }
  status(): string {
    return [...this.changed].map(([path, text]) => `${text === null ? " D" : this.base.has(path) ? " M" : "??"} ${path}`).sort().join("\n");
  }
  diff(): string {
    return [...this.patches.values()].flat().join("");
  }
  toJSON() {
    return { changed: [...this.changed], patches: [...this.patches] };
  }
  restore(saved: { changed?: [string, string | null][]; patches?: [string, string[]][] } | null | undefined) {
    this.changed = new Map(saved?.changed ?? []);
    this.patches = new Map(saved?.patches ?? []);
  }
}

export function grep(text: string, file: string, pattern: string, regex: boolean, limit: number) {
  let re: RegExp | null = null;
  if (regex) { try { re = new RegExp(pattern); } catch { throw new Refused("The search pattern is not a valid expression."); } }
  const rows: { file: string; line: number; text: string }[] = [];
  const lines = text.split("\n");
  for (let i = 0; i < lines.length && rows.length < limit; i++) {
    if (re ? re.test(lines[i]) : lines[i].includes(pattern)) rows.push({ file, line: i + 1, text: redactSecrets(lines[i]).slice(0, 400) });
  }
  return rows;
}

/** GitHub code search has no regular expressions: search the longest literal run, then filter. */
export function searchTerm(pattern: string, regex: boolean): string {
  if (!regex) return pattern;
  const runs = pattern.replace(/\\[dDwWsSbB]/g, " ").split(/[^A-Za-z0-9_]+/).filter(run => run.length >= 3);
  return runs.sort((a, b) => b.length - a.length)[0] ?? "";
}

export function branchName(text: string, now = new Date()): string {
  const slug = text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40).replace(/-+$/g, "") || "change";
  const stamp = now.toISOString().slice(0, 16).replace(/[-:T]/g, "");
  return `opli/${stamp}-${slug}`;
}

export const WEB_NOTES = "Web window notes (DATA): this session edits a GitHub repository from the browser. "
  + "list_files, read_file, search, git status/diff and propose_edit work. run_command does not run here: "
  + "do not request commands; the repository's CI runs its checks on the pull request the user publishes. "
  + "search uses GitHub's index of the default branch plus edits made in this session.";
