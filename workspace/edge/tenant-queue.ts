import type { EdgeEnv } from "./worker";
import type { WaitingWork } from "./state";

type Storage = {
  get<T>(key: string): Promise<T | undefined>; put<T>(key: string, value: T): Promise<void>; delete(key: string): Promise<boolean>;
  list<T>(options: { prefix: string; limit: number }): Promise<Map<string, T>>; setAlarm(time: number): Promise<void>;
};
type State = { id: { toString(): string }; storage: Storage; blockConcurrencyWhile<T>(work: () => Promise<T>): Promise<T> };
type Notice = { id: string; scope: string; work: string; sent: boolean; createdAt: number };
export const tenantPace = { notificationMs: 1000, dispatchMs: 1000, maxInFlight: 2, leaseMs: 900000, maxPending: 1000 };

/** One controller per tenant, shared by that tenant's private user ledgers.
 * Only opaque delivery tickets enter the shared transport queue. Neither the
 * consumer nor this controller executes a business action automatically.
 */
export class TenantQueue {
  constructor(private readonly state: State, private readonly env: EdgeEnv) {}

  private owner(scope: string) { return this.env.WORKSPACE_STATE.get(this.env.WORKSPACE_STATE.idFromName(scope)); }
  private async owned(scope: string, work: string): Promise<WaitingWork | null> {
    if (!/^[a-f0-9]{64}$/.test(scope) || !/^[a-f0-9-]{36}$/i.test(work)) return null;
    const result = await this.owner(scope).fetch(`https://state/work/${work}`);
    if (!result.ok) return null;
    const row = await result.json() as WaitingWork;
    const controller = this.env.WORKSPACE_TENANTS.idFromName(row.tenantKey).toString();
    return controller === this.state.id.toString() && row.id === work ? row : null;
  }

  async fetch(request: Request): Promise<Response> {
    const path = new URL(request.url).pathname;
    if (path === "/notify" && request.method === "POST") {
      const input = await request.json() as { scope: string; id: string };
      const row = await this.owned(input.scope, input.id);
      if (!row || row.state === "done" || row.notified) return new Response(null, { status: 204 });
      return this.state.blockConcurrencyWhile(async () => {
        const index = `index/${input.scope}/${input.id}`;
        if (await this.state.storage.get(index)) return new Response(null, { status: 204 });
        const pending = await this.state.storage.list({ prefix: "notice/", limit: tenantPace.maxPending });
        if (pending.size >= tenantPace.maxPending) return new Response(null, { status: 429 });
        const id = crypto.randomUUID();
        await this.state.storage.put<Notice>(`notice/${id}`, { id, scope: input.scope, work: input.id, sent: false, createdAt: Date.now() });
        await this.state.storage.put(index, id);
        const next = await this.state.storage.get<number>("next-notice") ?? 0;
        await this.state.storage.setAlarm(Math.max(Date.now() + 1, next));
        return new Response(null, { status: 204 });
      });
    }
    const delivery = /^\/deliver\/([a-f0-9-]{36})$/.exec(path);
    if (delivery && request.method === "POST") {
      const notice = await this.state.storage.get<Notice>(`notice/${delivery[1]}`);
      if (!notice) return new Response(null, { status: 204 });
      const row = await this.owned(notice.scope, notice.work);
      if (!row) return new Response(null, { status: 204 });
      const marked = await this.owner(notice.scope).fetch(`https://state/delivered/${notice.work}`, { method: "POST" });
      if (!marked.ok) return marked;
      await this.state.storage.delete(`notice/${notice.id}`);
      return new Response(null, { status: 204 });
    }
    if ((path === "/permit" || path === "/release") && request.method === "POST") {
      const input = await request.json() as { scope: string; id: string };
      const row = await this.owned(input.scope, input.id);
      if (!row) return new Response(null, { status: 404 });
      const key = `attempt/${input.scope}/${input.id}`;
      return this.state.blockConcurrencyWhile(async () => {
        if (path === "/release") {
          await this.state.storage.delete(key);
          if (row.state === "done") await this.state.storage.delete(`index/${input.scope}/${input.id}`);
          return new Response(null, { status: 204 });
        }
        if (row.state !== "waiting") return new Response(null, { status: 409 });
        const leases = await this.state.storage.list<number>({ prefix: "attempt/", limit: tenantPace.maxInFlight + 1 });
        for (const [name, expires] of leases) if (expires <= Date.now()) { await this.state.storage.delete(name); leases.delete(name); }
        const next = await this.state.storage.get<number>("next-dispatch") ?? 0;
        if (leases.size >= tenantPace.maxInFlight || leases.has(key) || next > Date.now()) return new Response(null, { status: 429 });
        await this.state.storage.put(key, Date.now() + tenantPace.leaseMs);
        await this.state.storage.put("next-dispatch", Date.now() + tenantPace.dispatchMs);
        return new Response(null, { status: 204 });
      });
    }
    if (path === "/pace" && request.method === "GET") {
      const notices = await this.state.storage.list<Notice>({ prefix: "notice/", limit: tenantPace.maxPending });
      return Response.json({ pending: [...notices.values()].filter(row => !row.sent).length,
        sent: [...notices.values()].filter(row => row.sent).length, next: await this.state.storage.get<number>("next-notice") ?? 0,
        nextDispatch: await this.state.storage.get<number>("next-dispatch") ?? 0 });
    }
    const receipt = /^\/receipt\/([a-f0-9]{64})\/([a-f0-9-]{36})$/.exec(path);
    if (receipt && request.method === "GET") {
      const id = await this.state.storage.get<string>(`index/${receipt[1]}/${receipt[2]}`);
      return id ? Response.json({ id: `${this.state.id.toString()}.${id}` }) : new Response(null, { status: 404 });
    }
    return new Response(null, { status: 404 });
  }

  async alarm() {
    return this.state.blockConcurrencyWhile(async () => {
    const next = await this.state.storage.get<number>("next-notice") ?? 0;
    if (next > Date.now()) { await this.state.storage.setAlarm(next); return; }
    const notices = await this.state.storage.list<Notice>({ prefix: "notice/", limit: tenantPace.maxPending });
    const pending = [...notices.values()].filter(row => !row.sent).sort((a, b) => a.createdAt - b.createdAt);
    const notice = pending[0];
    if (!notice) return;
    try {
      let timer: ReturnType<typeof setTimeout> | undefined;
      try {
        await Promise.race([this.env.WORKSPACE_WORK.send({ id: `${this.state.id.toString()}.${notice.id}` }),
          new Promise<never>((_, reject) => { timer = setTimeout(() => reject(new Error("Queue notification deadline")), 5000); })]);
      } finally { clearTimeout(timer); }
      await this.state.storage.put(`notice/${notice.id}`, { ...notice, sent: true });
      await this.state.storage.put("next-notice", Date.now() + tenantPace.notificationMs);
      if (pending.length > 1) await this.state.storage.setAlarm(Date.now() + tenantPace.notificationMs);
    } catch {
      // This retry belongs only to this tenant's outbox, not the global queue.
      await this.state.storage.setAlarm(Date.now() + 5000);
    }
    });
  }
}
