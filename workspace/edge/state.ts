type Stored = { get<T>(key: string): Promise<T | undefined>; put<T>(key: string, value: T): Promise<void>; put(entries: Record<string, unknown>): Promise<void>; delete(key: string): Promise<boolean>; list<T>(options: { prefix: string; limit: number }): Promise<Map<string, T>> };
import type { EdgeEnv } from "./worker";
type State = { id: { toString(): string }; storage: Stored; blockConcurrencyWhile<T>(callback: () => Promise<T>): Promise<T> };

export type Snapshot = { object: string; headers: [string, string][]; savedAt: number };
export type WaitingWork = { id: string; tenantKey: string; path: string; method: string; contentType: string; object: string; digest: string; fingerprint: string; returnTo: string; label: string; createdAt: number; state: "waiting" | "sending" | "done"; notified: boolean };

/** Each object belongs to one authenticated user AND tenant, not a global cache. */
export class WorkspaceState {
  constructor(private readonly state: State, private readonly env: EdgeEnv) {}

  private async active(): Promise<WaitingWork[]> {
    const keys = await this.state.storage.list({ prefix: "active/", limit: 101 });
    const rows = await Promise.all([...keys.keys()].map(async key => {
      const row = await this.state.storage.get<WaitingWork>(`work/${key.slice(7)}`);
      if (!row || row.state === "done") { await this.state.storage.delete(key); return null; }
      return row;
    }));
    return rows.filter((row): row is WaitingWork => row !== null);
  }

  async fetch(request: Request): Promise<Response> {
    const url = new URL(request.url);
    const key = url.pathname.slice(1);
    if (/^submission\/[a-f0-9]{64}$/.test(key) && request.method === "POST") {
      const input = await request.json() as { digest: string; complete?: boolean; result?: unknown };
      return this.state.blockConcurrencyWhile(async () => {
        const previous = await this.state.storage.get<{ digest: string; state: "started" | "done"; result?: unknown }>(key);
        if (input.complete) {
          if (!previous || previous.digest !== input.digest || previous.state !== "started") return new Response(null, { status: 409 });
          await this.state.storage.put(key, { digest: input.digest, state: "done", result: input.result });
          return new Response(null, { status: 204 });
        }
        if (previous) {
          if (previous.digest === input.digest && previous.state === "done") return Response.json({ result: previous.result });
          return new Response(null, { status: 409 });
        }
        await this.state.storage.put(key, { digest: input.digest, state: "started" });
        return new Response(null, { status: 201 });
      });
    }
    if (key.startsWith("snapshot/") && /^[a-f0-9]{64}$/.test(key.slice(9))) {
      if (request.method === "DELETE") {
        const previous = await this.state.storage.get<Snapshot>(key);
        await this.state.storage.delete(key);
        if (previous) await this.env.WORKSPACE_UPLOADS.delete(previous.object);
        return new Response(null, { status: 204 });
      }
      if (request.method === "GET") {
        const snapshot = await this.state.storage.get<Snapshot>(key);
        if (!snapshot || snapshot.savedAt + 3_600_000 < Date.now()) return new Response(null, { status: 404 });
        const saved = await this.env.WORKSPACE_UPLOADS.get(snapshot.object);
        return saved ? new Response(await saved.arrayBuffer(), { headers: snapshot.headers }) : new Response(null, { status: 404 });
      }
      if (request.method === "PUT") {
        const body = await request.arrayBuffer();
        if (body.byteLength > 2 * 1024 * 1024) return new Response(null, { status: 413 });
        const headers: [string, string][] = [["content-type", request.headers.get("content-type") ?? "text/html; charset=utf-8"], ["cache-control", "private, no-store"]];
        for (const name of ["vary", "x-content-type-options", "referrer-policy", "x-frame-options", "content-security-policy"]) {
          const value = request.headers.get(name);
          if (value) headers.push([name, value]);
        }
        // R2 holds presentation bodies; a DO value is limited to 128 KiB.
        // Object identity includes the unforgeable DO id for this user/tenant.
        const object = `snapshot/${this.state.id.toString()}/${crypto.randomUUID()}`;
        const previous = await this.state.storage.get<Snapshot>(key);
        await this.env.WORKSPACE_UPLOADS.put(object, body);
        await this.state.storage.put<Snapshot>(key, { object, savedAt: Date.now(), headers });
        if (previous) await this.env.WORKSPACE_UPLOADS.delete(previous.object);
        return new Response(null, { status: 204 });
      }
    }
    if (key === "work" && request.method === "GET") {
      const rows = await this.active();
      return Response.json(rows.map(({ id, path, method, createdAt, state, returnTo, label }) => ({ id, path, method, createdAt, state, returnTo, label })), { headers: { "cache-control": "private, no-store" } });
    }
    if (key === "outbox" && request.method === "GET") {
      const rows = await this.active();
      return Response.json(rows.filter(row => !row.notified).map(row => ({ id: row.id })));
    }
    if (key === "work" && request.method === "POST") {
      const item = await request.json() as WaitingWork;
      if (!/^[a-f0-9-]{36}$/.test(item.id) || !item.path.startsWith("/") || item.path.startsWith("//")) return new Response(null, { status: 400 });
      return this.state.blockConcurrencyWhile(async () => {
        const previous = await this.state.storage.get<WaitingWork>(`work/${item.id}`);
        if (previous) return Response.json(previous, { status: previous.digest === item.digest && previous.path === item.path && previous.method === item.method ? 200 : 409 });
        const pending = await this.state.storage.get<string>(`pending/${item.fingerprint}`);
        const match = pending ? await this.state.storage.get<WaitingWork>(`work/${pending}`) : undefined;
        if (match && match.state !== "done") return Response.json(match);
        if ((await this.active()).length >= 100) return new Response(null, { status: 413 });
        await this.state.storage.put({ [`work/${item.id}`]: { ...item, state: "waiting", notified: false },
          [`pending/${item.fingerprint}`]: item.id, [`active/${item.id}`]: true });
        return Response.json(item, { status: 201 });
      });
    }
    if (/^pending\/[a-f0-9]{64}$/.test(key) && request.method === "GET") {
      const id = await this.state.storage.get<string>(key);
      const item = id ? await this.state.storage.get<WaitingWork>(`work/${id}`) : undefined;
      return item && item.state !== "done" ? Response.json({ id: item.id }) : new Response(null, { status: 404 });
    }
    if (/^work\/[a-f0-9-]{36}$/.test(key) && request.method === "GET") {
      const item = await this.state.storage.get<WaitingWork>(key);
      return item ? Response.json(item) : new Response(null, { status: 404 });
    }
    if (/^(?:claim|complete)\/[a-f0-9-]{36}$/.test(key) && request.method === "POST") {
      return this.state.blockConcurrencyWhile(async () => {
        const [operation, id] = key.split("/");
        const item = await this.state.storage.get<WaitingWork>(`work/${id}`);
        if (!item) return new Response(null, { status: 404 });
        if (operation === "claim" && item.state !== "waiting") return new Response(null, { status: 409 });
        const updated = { ...item, state: operation === "claim" ? "sending" as const : "done" as const };
        await this.state.storage.put(`work/${id}`, updated);
        if (updated.state === "done") await this.state.storage.delete(`active/${id}`);
        return Response.json(updated);
      });
    }
    if (/^delivered\/[a-f0-9-]{36}$/.test(key) && request.method === "POST") {
      // Queue messages are at least once. Repeated delivery can only set this
      // marker; it cannot claim or execute the action (no supported contract).
      return this.state.blockConcurrencyWhile(async () => {
        const item = await this.state.storage.get<WaitingWork>(`work/${key.slice(10)}`);
        if (item) await this.state.storage.put(`work/${item.id}`, { ...item, notified: true });
        return new Response(null, { status: 204 });
      });
    }
    return new Response(null, { status: 404 });
  }
}
