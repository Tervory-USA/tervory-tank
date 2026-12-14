"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  LIMITS, Refused, WEB_NOTES, Workspace, applyHunks, branchName, grep, redactSecrets, searchTerm, secretPath,
  splitDiff, splitHunks, validPath, type TreeEntry,
} from "./engine";

type Mode = "ask" | "auto-edit" | "plan";
type EditFile = { name: string; creating: boolean; hunks: string[]; chosen: boolean[]; after: string };
type Item =
  | { kind: "user"; text: string }
  | { kind: "answer"; text: string; model?: string; cost?: number | null }
  | { kind: "tool"; text: string; failed?: boolean }
  | { kind: "edit"; id: string; files: EditFile[]; status: "pending" | "applied" | "rejected" }
  | { kind: "command"; command: string }
  | { kind: "note"; text: string }
  | { kind: "error"; text: string }
  | { kind: "plan" };
type Repo = { full: string; branch: string; baseSha: string; baseTree: string };
type Saved = {
  repo: Repo | null; thread: string | null; items: Item[]; mode: Mode; cost: number; costKnown: boolean;
  history: { kind: string; content: string }[]; overlay: ReturnType<Workspace["toJSON"]> | null;
  publishBranch: string | null; headSha: string | null; prUrl: string | null; title: string | null;
};
type RepoRow = { full_name: string; private: boolean; pushed_at: string; description: string | null };
type CodeRequest = { name: string; arguments: Record<string, unknown> };
type Plan = { answer: string; requests: CodeRequest[]; turn?: { model?: string; cost_usd?: number | null } };

const TOKEN_KEY = "opli.github.v1";
const SESSION_KEY = "opli.session.v1";
const TOKEN_LINK = "https://github.com/settings/personal-access-tokens/new?name=OPLI%20on%20Tervory&description=OPLI%20at%20app.tervory.com&target_name=Tervory-USA&expires_in=90&contents=write&pull_requests=write&metadata=read";
const empty: Saved = { repo: null, thread: null, items: [], mode: "ask", cost: 0, costKnown: true, history: [], overlay: null,
  publishBranch: null, headSha: null, prUrl: null, title: null };

const uuid = () => crypto.randomUUID();
const bytes = (value: string) => new TextEncoder().encode(value).length;
const money = (value: number | null | undefined) => typeof value === "number" && Number.isFinite(value) ? `$${value.toFixed(4)}` : "AI was used";

class HttpError extends Error { constructor(public status: number, message: string) { super(message); } }

async function call(path: string, init: RequestInit & { token?: string } = {}): Promise<unknown> {
  const headers = new Headers(init.headers);
  if (init.body) headers.set("content-type", "application/json");
  if (init.token) headers.set("x-opli-github", init.token);
  const response = await fetch(`/opli/api/${path}`, { ...init, headers, cache: "no-store" });
  const text = await response.text();
  let data: unknown = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = null; }
  if (!response.ok) {
    const fields = (data && typeof data === "object" ? data : {}) as { error?: unknown; message?: unknown };
    const message = typeof fields.error === "string" && fields.error ? fields.error
      : typeof fields.message === "string" && fields.message ? `GitHub: ${fields.message}`
      : `Request failed (${response.status}).`;
    throw new HttpError(response.status, message);
  }
  return data;
}

function decodeBase64(value: string): Uint8Array {
  const raw = atob(value.replace(/\s/g, ""));
  const out = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

function DiffView({ text }: { text: string }) {
  return <pre className="opli-diff">{text.split("\n").map((line, i) =>
    <span key={i} className={line.startsWith("+") && !line.startsWith("+++") ? "add" : line.startsWith("-") && !line.startsWith("---") ? "del" : line.startsWith("@@") ? "hunk" : ""}>{line}{"\n"}</span>)}</pre>;
}

export function OpliWindow({ account }: { account: string }) {
  const [token, setToken] = useState<string>("");
  const [tokenInput, setTokenInput] = useState("");
  const [state, setState] = useState<Saved>(empty);
  const [loaded, setLoaded] = useState(false);
  const [repos, setRepos] = useState<RepoRow[] | null>(null);
  const [repoFilter, setRepoFilter] = useState("");
  const [picking, setPicking] = useState(false);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [showChanges, setShowChanges] = useState(false);
  const [, setTick] = useState(0);
  const ws = useRef(new Workspace());
  const texts = useRef(new Map<string, string>());
  const waiting = useRef(new Map<string, (files: EditFile[] | null) => void>());
  const stopped = useRef(false);
  const stateRef = useRef(state);
  stateRef.current = state;
  const bottom = useRef<HTMLDivElement>(null);

  const update = useCallback((change: Partial<Saved> | ((current: Saved) => Partial<Saved>)) => {
    setState(current => {
      const next = { ...current, ...(typeof change === "function" ? change(current) : change) };
      stateRef.current = next;
      return next;
    });
  }, []);
  const push = useCallback((item: Item) => update(current => ({ items: [...current.items, item].slice(-400) })), [update]);

  // The shared service worker makes OPLI installable from the browser's Add to Home Screen.
  useEffect(() => {
    if ("serviceWorker" in navigator && window.isSecureContext) void navigator.serviceWorker.register("/sw.js", { scope: "/", updateViaCache: "none" }).catch(() => undefined);
  }, []);
  // Restore the token and the last session on this device.
  useEffect(() => {
    const saved = localStorage.getItem(TOKEN_KEY) ?? "";
    setToken(saved);
    try {
      const session = JSON.parse(localStorage.getItem(SESSION_KEY) ?? "null") as Saved | null;
      if (session && typeof session === "object") {
        const items = (session.items ?? []).map(item => item.kind === "edit" && item.status === "pending" ? { ...item, status: "rejected" as const } : item);
        setState({ ...empty, ...session, items });
        ws.current.restore(session.overlay);
      }
    } catch { /* a broken saved session starts fresh */ }
    setLoaded(true);
  }, []);
  useEffect(() => {
    if (!loaded) return;
    try { localStorage.setItem(SESSION_KEY, JSON.stringify({ ...state, overlay: ws.current.toJSON() })); } catch { /* storage full */ }
  }, [state, loaded]);
  useEffect(() => { bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" }); }, [state.items.length, busy]);

  const gh = useCallback((path: string, init: RequestInit = {}) => call(`gh/${path}`, { ...init, token }), [token]);

  // Load the repository tree for the saved base commit (after a reload) or a fresh pick.
  const loadTree = useCallback(async (repo: Repo) => {
    const tree = await gh(`repos/${repo.full}/git/trees/${repo.baseSha}?recursive=1`) as { sha: string; truncated: boolean; tree: { path: string; type: string; sha: string; size?: number; mode: string }[] };
    const entries: TreeEntry[] = tree.tree.filter(entry => entry.type === "blob").map(entry => ({ path: entry.path, sha: entry.sha, size: entry.size ?? 0, mode: entry.mode }));
    const saved = ws.current.toJSON();
    ws.current = new Workspace(entries, tree.truncated);
    ws.current.restore(saved);
    texts.current.clear();
    setTick(t => t + 1);
    return tree.sha;
  }, [gh]);

  useEffect(() => {
    if (loaded && token && state.repo && !ws.current.base.size) loadTree(state.repo).catch(error => push({ kind: "error", text: (error as Error).message }));
  }, [loaded, token, state.repo, loadTree, push]);

  const listRepos = useCallback(async () => {
    setPicking(true);
    if (repos) return;
    try {
      const rows = await gh("user/repos?per_page=100&sort=pushed&affiliation=owner,collaborator,organization_member") as RepoRow[];
      setRepos(rows);
    } catch (error) { setRepos([]); push({ kind: "error", text: (error as Error).message }); }
  }, [gh, repos, push]);

  const openRepo = useCallback(async (full: string) => {
    const current = stateRef.current;
    if (ws.current.changed.size && !current.prUrl && !confirm("You have changes that are not published. Start over in another repository?")) return;
    setBusy("Opening repository");
    try {
      const info = await gh(`repos/${full}`) as { default_branch: string; full_name: string };
      const head = await gh(`repos/${full}/git/ref/heads/${info.default_branch}`) as { object: { sha: string } };
      const repo: Repo = { full: info.full_name, branch: info.default_branch, baseSha: head.object.sha, baseTree: "" };
      ws.current = new Workspace();
      repo.baseTree = await loadTree(repo);
      update({ ...empty, mode: current.mode, repo, items: [{ kind: "note", text: `Working in ${repo.full} from ${repo.branch} at ${repo.baseSha.slice(0, 7)}.` }] });
      setPicking(false);
    } catch (error) { push({ kind: "error", text: (error as Error).message }); }
    finally { setBusy(null); }
  }, [gh, loadTree, update, push]);

  const readText = useCallback(async (path: string): Promise<string | null> => {
    if (ws.current.changed.has(path)) return ws.current.changed.get(path) ?? null;
    const entry = ws.current.base.get(path);
    if (!entry) return null;
    if (entry.mode === "120000" || entry.mode === "160000") throw new Refused("Links and submodules can't be read here.");
    if (entry.size > LIMITS.fileBytes) throw new Refused("That file is larger than 200 KB.");
    const cached = texts.current.get(path);
    if (cached !== undefined) return cached;
    const blob = await gh(`repos/${stateRef.current.repo!.full}/git/blobs/${entry.sha}`) as { content: string; encoding: string };
    let text: string;
    try { text = new TextDecoder("utf-8", { fatal: true }).decode(decodeBase64(blob.content)); }
    catch { throw new Refused("That file is not text."); }
    if (text.includes("\0")) throw new Refused("That file is not text.");
    texts.current.set(path, text);
    return text;
  }, [gh]);

  const askEdit = useCallback((files: EditFile[]) => new Promise<EditFile[] | null>(resolve => {
    const id = uuid();
    waiting.current.set(id, resolve);
    push({ kind: "edit", id, files, status: "pending" });
  }), [push]);

  const runTool = useCallback(async (request: CodeRequest, mode: Mode): Promise<Record<string, unknown>> => {
    const args = request.arguments ?? {};
    const repo = stateRef.current.repo!;
    switch (request.name) {
      case "list_files": {
        const result = ws.current.files();
        push({ kind: "tool", text: `Listed ${result.files.length} files` });
        return result;
      }
      case "read_file": {
        const path = args.path;
        if (!validPath(path) || secretPath(path)) throw new Refused();
        const text = await readText(path);
        push({ kind: "tool", text: `Read ${path}${text === null ? " (new file)" : ""}` });
        return text === null ? { exists: false, text: "", size: 0 } : { exists: true, text: redactSecrets(text), size: bytes(text) };
      }
      case "search": {
        const pattern = args.pattern; const regex = args.regex === true;
        if (typeof pattern !== "string" || !pattern || pattern.length > 500) throw new Refused();
        const matches: { file: string; line: number; text: string }[] = [];
        for (const [path, text] of ws.current.changed) if (text !== null && !secretPath(path)) matches.push(...grep(text, path, pattern, regex, LIMITS.matches - matches.length));
        const term = searchTerm(pattern, regex);
        let note: string | undefined;
        if (term && matches.length < LIMITS.matches) {
          try {
            const found = await gh(`search/code?per_page=30&q=${encodeURIComponent(`${term.slice(0, 200)} repo:${repo.full}`)}`) as { items: { path: string }[] };
            for (const item of found.items.slice(0, 20)) {
              if (ws.current.changed.has(item.path) || secretPath(item.path) || !ws.current.base.has(item.path)) continue;
              try {
                const text = await readText(item.path);
                if (text !== null) matches.push(...grep(text, item.path, pattern, regex, LIMITS.matches - matches.length));
              } catch { /* skip large or binary files */ }
              if (matches.length >= LIMITS.matches) break;
            }
          } catch (error) { note = `GitHub search failed: ${(error as Error).message}`; }
        }
        push({ kind: "tool", text: `Searched for “${pattern.slice(0, 80)}”: ${matches.length} matches` });
        return { matches, truncated: matches.length >= LIMITS.matches, ...(note ? { note } : {}) };
      }
      case "git": {
        push({ kind: "tool", text: `Checked git ${args.action === "diff" ? "diff" : "status"}` });
        if (args.action === "status") return { code: 0, output: ws.current.status() };
        if (args.action === "diff") return { code: 0, output: ws.current.diff() };
        throw new Refused();
      }
      case "propose_edit": {
        const diff = args.diff;
        if (typeof diff !== "string" || bytes(diff) > LIMITS.fileBytes || redactSecrets(diff) !== diff) throw new Refused();
        const files: EditFile[] = [];
        for (const file of splitDiff(diff.endsWith("\n") ? diff : diff + "\n")) {
          const before = await readText(file.name);
          if (file.creating && before !== null) throw new Refused(`${file.name} already exists. Read it and edit it instead.`);
          if (!file.creating && before === null) throw new Refused(`${file.name} does not exist.`);
          const { hunks } = splitHunks(file.patch);
          const after = applyHunks(before ?? "", hunks);
          if (bytes(after) > LIMITS.fileBytes || redactSecrets(after) !== after) throw new Refused();
          files.push({ name: file.name, creating: file.creating, hunks: hunks.map(h => h.text), chosen: hunks.map(() => true), after });
        }
        const decided = mode === "auto-edit" ? files : await askEdit(files);
        if (!decided) return { applied: false };
        let any = false;
        for (const file of decided) {
          const before = await readText(file.name);
          const all = splitHunks(file.hunks.length ? `--- x\n+++ y\n${file.hunks.join("")}` : "--- x\n+++ y\n").hunks;
          const picked = all.filter((_, i) => file.chosen[i]);
          if (!picked.length) continue;
          const after = applyHunks(before ?? "", picked);
          ws.current.changed.set(file.name, after);
          const header = `--- ${file.creating ? "/dev/null" : "a/" + file.name}\n+++ b/${file.name}\n`;
          ws.current.patches.set(file.name, [...(ws.current.patches.get(file.name) ?? []), header + picked.map(h => h.text).join("")]);
          any = true;
        }
        setTick(t => t + 1);
        if (mode === "auto-edit") push({ kind: "tool", text: `Applied an edit to ${decided.map(f => f.name).join(", ")}` });
        return { applied: any };
      }
      case "run_command": {
        const command = typeof args.command === "string" ? args.command : "";
        push({ kind: "command", command: command.slice(0, 2000) });
        return { ran: false, reason: "The web window does not run commands. CI runs the repository's checks on the pull request. Continue without running it." };
      }
      default:
        push({ kind: "tool", text: `${request.name} isn't available in the web window`, failed: true });
        return { error: "Not available in the web window." };
    }
  }, [gh, push, readText, askEdit]);

  const send = useCallback(async (raw: string) => {
    const text = raw.trim();
    const current = stateRef.current;
    if (!text || busy || !current.repo) return;
    stopped.current = false;
    setBusy("Thinking");
    try {
      let thread = current.thread;
      if (!thread) {
        const created = await call("tank/threads", { method: "POST", body: "{}" }) as { thread_id: string };
        thread = created.thread_id;
        update({ thread, title: current.title ?? text.slice(0, 120) });
      }
      // Project notes ride as history, as in the CLI: AGENTS.md from the repository, plus the web window's limits.
      const notes: { kind: string; content: string }[] = [{ kind: "project", content: WEB_NOTES }];
      try {
        const agents = await readText("AGENTS.md");
        if (agents) notes.push({ kind: "project", content: redactSecrets(agents).slice(0, 60_000) });
      } catch { /* no AGENTS.md */ }
      const previous = [...notes, ...current.history];
      while (previous.length > 40 || previous.reduce((n, item) => n + bytes(item.content), 0) > 190_000) previous.splice(notes.length, 1);
      const history = [...current.history, { kind: "user", content: redactSecrets(text) }];
      const remember = (kind: string, content: string) => {
        content = redactSecrets(content);
        if (bytes(content) > 50_000) content = content.slice(0, 50_000);
        history.push({ kind, content });
        while (history.length > 36 || history.reduce((n, item) => n + bytes(item.content), 0) > 150_000) history.shift();
      };
      push({ kind: "user", text });
      const promptId = uuid();
      let results: { name: string; output: string }[] = [];
      for (let round = 0; round < LIMITS.rounds; round++) {
        if (stopped.current) { push({ kind: "note", text: "Stopped. Nothing else was sent." }); break; }
        setBusy(round ? "Working" : "Thinking");
        const mode = stateRef.current.mode;
        const plan = await call(`tank/threads/${thread}/code-turn`, { method: "POST", body: JSON.stringify({
          text: redactSecrets(text), model: "auto", mode, tool_results: results, prompt_id: promptId, request_id: uuid(),
          continuation: round > 0, history: previous,
        }) }) as Plan;
        if (typeof plan?.answer !== "string" || !Array.isArray(plan.requests)) throw new Error("Tank sent an invalid answer.");
        const cost = typeof plan.turn?.cost_usd === "number" ? plan.turn.cost_usd : null;
        update(s => ({ cost: s.cost + (cost ?? 0), costKnown: s.costKnown && cost !== null }));
        if (plan.answer) { remember("assistant", plan.answer); push({ kind: "answer", text: plan.answer, model: plan.turn?.model, cost }); }
        else push({ kind: "tool", text: `${plan.turn?.model ?? "Auto"} · ${money(cost)}` });
        if (!plan.requests.length) { if (mode === "plan" && plan.answer) push({ kind: "plan" }); break; }
        let blocked = false;
        const next: { name: string; output: string }[] = [];
        for (const request of plan.requests) {
          if (stopped.current) break;
          remember("tool", JSON.stringify({ name: request.name, arguments: request.arguments }));
          let result: Record<string, unknown>;
          try { result = await runTool(request, mode); }
          catch (error) {
            const message = error instanceof Refused ? error.message : `Code tool refused: ${(error as Error).message}`;
            push({ kind: "tool", text: `${request.name}: ${message}`, failed: true });
            result = { error: message };
          }
          if (result.applied === false) blocked = true;
          let output = redactSecrets(JSON.stringify({ arguments: request.arguments, result }));
          if (bytes(output) > 400_000) output = JSON.stringify({ error: "Code tool result exceeds the limit." });
          next.push({ name: request.name, output });
          if (blocked) break;
        }
        results = next;
        while (results.reduce((n, item) => n + bytes(item.output), 0) > 1_400_000) results.shift();
        if (blocked) { push({ kind: "note", text: "Edit not applied. Tell OPLI what to do instead." }); break; }
        if (round === LIMITS.rounds - 1) push({ kind: "note", text: "OPLI reached its step limit for this request. Send “continue” to carry on." });
      }
      update({ history });
    } catch (error) {
      push({ kind: "error", text: (error as Error).message });
    } finally { setBusy(null); }
  }, [busy, update, push, readText, runTool]);

  const decide = useCallback((id: string, files: EditFile[] | null) => {
    const resolve = waiting.current.get(id);
    waiting.current.delete(id);
    update(s => ({ items: s.items.map(item => item.kind === "edit" && item.id === id ? { ...item, files: files ?? item.files, status: files ? "applied" : "rejected" } : item) }));
    resolve?.(files);
  }, [update]);

  const toggleHunk = useCallback((id: string, f: number, h: number) => {
    update(s => ({ items: s.items.map(item => item.kind !== "edit" || item.id !== id ? item : {
      ...item, files: item.files.map((file, fi) => fi !== f ? file : { ...file, chosen: file.chosen.map((c, hi) => hi === h ? !c : c) }),
    }) }));
  }, [update]);

  const publish = useCallback(async () => {
    const current = stateRef.current;
    const repo = current.repo;
    if (!repo || !ws.current.changed.size || busy) return;
    setBusy("Publishing");
    try {
      const tree: { path: string; mode: string; type: "blob"; sha: string | null }[] = [];
      for (const [path, text] of ws.current.changed) {
        const mode = ws.current.base.get(path)?.mode ?? "100644";
        if (text === null) { tree.push({ path, mode, type: "blob", sha: null }); continue; }
        const blob = await gh(`repos/${repo.full}/git/blobs`, { method: "POST", body: JSON.stringify({ content: text, encoding: "utf-8" }) }) as { sha: string };
        tree.push({ path, mode: mode === "100755" ? "100755" : "100644", type: "blob", sha: blob.sha });
      }
      const made = await gh(`repos/${repo.full}/git/trees`, { method: "POST", body: JSON.stringify({ base_tree: repo.baseTree, tree }) }) as { sha: string };
      const title = (current.title ?? "Change from OPLI").replace(/\s+/g, " ").slice(0, 72);
      const parent = current.headSha ?? repo.baseSha;
      const commit = await gh(`repos/${repo.full}/git/commits`, { method: "POST", body: JSON.stringify({
        message: `${title}\n\nMade in OPLI on app.tervory.com. Tank thread ${current.thread ?? "none"}.`, tree: made.sha, parents: [parent],
      }) }) as { sha: string };
      if (current.publishBranch && current.prUrl) {
        await gh(`repos/${repo.full}/git/refs/heads/${current.publishBranch}`, { method: "PATCH", body: JSON.stringify({ sha: commit.sha, force: false }) });
        update({ headSha: commit.sha });
        push({ kind: "note", text: `Pushed the latest changes to ${current.publishBranch}.` });
      } else {
        const branch = branchName(title);
        await gh(`repos/${repo.full}/git/refs`, { method: "POST", body: JSON.stringify({ ref: `refs/heads/${branch}`, sha: commit.sha }) });
        const pr = await gh(`repos/${repo.full}/pulls`, { method: "POST", body: JSON.stringify({
          title, head: branch, base: repo.branch, draft: false,
          body: `${current.items.filter(i => i.kind === "user").map(i => `> ${(i as { text: string }).text.slice(0, 500)}`).join("\n\n")}\n\nMade in OPLI on app.tervory.com. Every model turn ran through Tank (thread \`${current.thread ?? "none"}\`).`,
        }) }) as { html_url: string };
        update({ publishBranch: branch, headSha: commit.sha, prUrl: pr.html_url });
        push({ kind: "note", text: `Pull request opened: ${pr.html_url}` });
      }
    } catch (error) { push({ kind: "error", text: `Publish failed: ${(error as Error).message}` }); }
    finally { setBusy(null); }
  }, [busy, gh, update, push]);

  const reset = useCallback(() => {
    if (ws.current.changed.size && !stateRef.current.prUrl && !confirm("Discard the changes that are not published?")) return;
    const repo = stateRef.current.repo;
    ws.current.changed.clear(); ws.current.patches.clear();
    update({ ...empty, mode: stateRef.current.mode, repo, items: repo ? [{ kind: "note", text: `New session in ${repo.full}.` }] : [] });
    if (repo) openRepo(repo.full).catch(() => undefined);
  }, [update, openRepo]);

  const saveToken = useCallback(async () => {
    const value = tokenInput.trim();
    if (!/^(github_pat_|gh[pousr]_)/.test(value)) { push({ kind: "error", text: "That doesn't look like a GitHub token." }); return; }
    try {
      // App installation tokens can't read /user; GitHub answers 403 for those, which is fine.
      await call("gh/user", { token: value }).catch(error => { if (!(error instanceof HttpError && error.status === 403)) throw error; });
      localStorage.setItem(TOKEN_KEY, value);
      setToken(value); setTokenInput("");
    } catch (error) { push({ kind: "error", text: `GitHub refused the token: ${(error as Error).message}` }); }
  }, [tokenInput, push]);

  const changed = ws.current.changed.size;
  const filtered = useMemo(() => (repos ?? []).filter(r => r.full_name.toLowerCase().includes(repoFilter.toLowerCase())), [repos, repoFilter]);

  if (!loaded) return <main className="opli" />;

  return (
    <main className="opli">
      <header className="opli-top">
        <div className="opli-title"><span className="opli-dot" aria-hidden />OPLI</div>
        {token && <button className="opli-repo" onClick={listRepos} disabled={!!busy}>{state.repo ? state.repo.full : "Choose a repository"}</button>}
        {state.repo && <select aria-label="Mode" value={state.mode} onChange={e => update({ mode: e.target.value as Mode })} disabled={!!busy}>
          <option value="ask">Ask before each edit</option><option value="auto-edit">Apply edits</option><option value="plan">Plan first</option>
        </select>}
        <span className="opli-cost" title="Spent in this session, from Tank's receipts">{state.costKnown ? money(state.cost) : `${money(state.cost)}+`}</span>
        {state.repo && <button onClick={() => setShowChanges(v => !v)} disabled={!changed}>{changed} changed</button>}
        {state.repo && <button className="opli-primary" onClick={publish} disabled={!changed || !!busy}>{state.prUrl ? "Push changes" : "Publish PR"}</button>}
        {state.prUrl && <a className="opli-pr" href={state.prUrl} target="_blank" rel="noreferrer">Open PR</a>}
        {state.repo && <button onClick={reset} disabled={!!busy}>New</button>}
      </header>

      {!token && <section className="opli-setup">
        <h1>Connect GitHub</h1>
        <p>OPLI edits your repositories through a GitHub token that stays on this device. Create one with Contents and Pull requests set to Read and write for Tervory-USA, then paste it here.</p>
        <p><a href={TOKEN_LINK} target="_blank" rel="noreferrer">Create the token on GitHub</a></p>
        <div className="opli-row">
          <input type="password" autoComplete="off" placeholder="github_pat_…" value={tokenInput} onChange={e => setTokenInput(e.target.value)} />
          <button className="opli-primary" onClick={saveToken} disabled={!tokenInput}>Save</button>
        </div>
        {state.items.filter(i => i.kind === "error").slice(-1).map((i, k) => <p key={k} className="opli-error" role="alert">{(i as { text: string }).text}</p>)}
        <p className="opli-small">Signed in to {account}. Model turns run through Tank and appear in your ledger.</p>
      </section>}

      {token && (picking || !state.repo) && <section className="opli-picker">
        <div className="opli-row">
          <input autoFocus placeholder="Filter, or type owner/repository" value={repoFilter} onChange={e => setRepoFilter(e.target.value)} onFocus={() => { if (!repos) listRepos(); }} />
          {state.repo && <button onClick={() => setPicking(false)}>Close</button>}
        </div>
        {!repos && <p className="opli-small"><button onClick={listRepos}>Load my repositories</button></p>}
        {!state.repo && state.items.filter(i => i.kind === "error").slice(-1).map((i, k) => <p key={k} className="opli-error" role="alert">{(i as { text: string }).text}</p>)}
        {/^[A-Za-z0-9-]+\/[A-Za-z0-9_.-]+$/.test(repoFilter.trim()) && !filtered.some(r => r.full_name.toLowerCase() === repoFilter.trim().toLowerCase()) &&
          <p><button onClick={() => openRepo(repoFilter.trim())} disabled={!!busy}>Open {repoFilter.trim()}</button></p>}
        <ul>{filtered.slice(0, 60).map(r => <li key={r.full_name}><button onClick={() => openRepo(r.full_name)} disabled={!!busy}>
          <strong>{r.full_name}</strong>{r.private && <small> private</small>}{r.description && <span>{r.description}</span>}</button></li>)}</ul>
      </section>}

      {showChanges && changed > 0 && <section className="opli-changes">
        {[...ws.current.changed.keys()].sort().map(path => <details key={path}><summary>{ws.current.base.has(path) ? "Changed" : "New"} {path}</summary>
          <DiffView text={(ws.current.patches.get(path) ?? []).join("")} /></details>)}
      </section>}

      {state.repo && !picking && <section className="opli-log" aria-live="polite">
        {state.items.length <= 1 && <div className="opli-empty"><h1>What should change in {state.repo.full}?</h1>
          <p>Describe the change. OPLI reads the code, proposes edits for you to approve, and opens a pull request when you press Publish.</p></div>}
        {state.items.map((item, index) => {
          if (item.kind === "user") return <div key={index} className="opli-user">{item.text}</div>;
          if (item.kind === "answer") return <div key={index} className="opli-answer"><div className="opli-text">{item.text}</div>
            <div className="opli-meta">{item.model ?? "Auto"} · {money(item.cost)}</div></div>;
          if (item.kind === "tool") return <div key={index} className={`opli-tool${item.failed ? " failed" : ""}`}>{item.text}</div>;
          if (item.kind === "note") return <div key={index} className="opli-note">{item.text.startsWith("Pull request opened: ") ? <>Pull request opened: <a href={item.text.slice(21)} target="_blank" rel="noreferrer">{item.text.slice(21)}</a></> : item.text}</div>;
          if (item.kind === "error") return <div key={index} className="opli-error" role="alert">{item.text}</div>;
          if (item.kind === "command") return <div key={index} className="opli-tool">Skipped command (CI runs checks): <code>{item.command}</code></div>;
          if (item.kind === "plan") return <div key={index} className="opli-note"><button className="opli-primary" disabled={!!busy || index !== state.items.length - 1}
            onClick={() => { update({ mode: "ask" }); setTimeout(() => send("Execute the approved plan."), 0); }}>Approve plan and start</button></div>;
          return <div key={index} className={`opli-edit ${item.status}`}>
            <div className="opli-edit-head">{item.status === "pending" ? "Proposed edit" : item.status === "applied" ? "Edit applied" : "Edit not applied"}</div>
            {item.files.map((file, f) => <div key={file.name}><div className="opli-file">{file.creating ? "New " : ""}{file.name}</div>
              {file.hunks.map((hunk, h) => <label key={h} className="opli-hunk">
                {item.status === "pending" && file.hunks.length > 1 && <input type="checkbox" checked={file.chosen[h]} onChange={() => toggleHunk(item.id, f, h)} />}
                <DiffView text={hunk} /></label>)}</div>)}
            {item.status === "pending" && <div className="opli-row">
              <button className="opli-primary" onClick={() => decide(item.id, item.files)}>Apply</button>
              <button onClick={() => decide(item.id, null)}>Don&apos;t apply</button></div>}
          </div>;
        })}
        {busy && <div className="opli-busy">{busy}…</div>}
        <div ref={bottom} />
      </section>}

      {state.repo && !picking && <form className="opli-compose" onSubmit={e => { e.preventDefault(); const t = input; setInput(""); send(t); }}>
        <textarea rows={2} placeholder={busy ? "OPLI is working…" : "Ask OPLI to change something"} value={input} onChange={e => setInput(e.target.value)}
          onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); const t = input; setInput(""); send(t); } }} disabled={!!busy && busy !== "Thinking" && busy !== "Working"} />
        {busy && (busy === "Thinking" || busy === "Working") ? <button type="button" onClick={() => { stopped.current = true; }}>Stop</button>
          : <button className="opli-primary" type="submit" disabled={!input.trim() || !!busy}>Send</button>}
      </form>}
    </main>
  );
}
