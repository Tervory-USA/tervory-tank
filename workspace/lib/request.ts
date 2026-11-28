export type EdgeObservation = { unavailable: boolean; tankFetch?: typeof fetch; denied?: boolean; idempotencyKey?: string; defer?: (request: Request) => Promise<void> };
type EdgeContext = { env: Record<string, unknown>; ctx: { workspaceEdge?: EdgeObservation } };

/** OpenNext's request-local context; absent in Node and the public site.
 * Keep this shared transport module import-free: site/lib/request.ts is a
 * source symlink and standalone contract harnesses compile it directly.
 */
export function edgeContext() {
  return (globalThis as unknown as Record<symbol, EdgeContext | undefined>)[Symbol.for("__cloudflare-context__")] ?? null;
}

export function noteUnavailable() {
  const observation = edgeContext()?.ctx.workspaceEdge;
  if (observation) observation.unavailable = true;
}

export function noteDenied() {
  const observation = edgeContext()?.ctx.workspaceEdge;
  if (observation) observation.denied = true;
}

/** One attempt only. Reads can be retried explicitly; writes may already have succeeded. */
export const requestBudget = { milliseconds: 30_000, streamMilliseconds: 15 * 60_000 };

export function tankFetchWithDeadline(input: RequestInfo | URL, init: RequestInit = {}) {
  return fetchWithDeadline(input, init, edgeContext()?.ctx.workspaceEdge?.tankFetch);
}

export async function fetchWithDeadline(input: RequestInfo | URL, init: RequestInit = {}, send: typeof fetch = globalThis.fetch): Promise<Response> {
  const controller = new AbortController();
  const caller = init.signal ?? (input instanceof Request ? input.signal : undefined);
  const signal = caller ? AbortSignal.any([caller, controller.signal]) : controller.signal;
  let timer: ReturnType<typeof setTimeout>;
  let totalTimer: ReturnType<typeof setTimeout>;
  let rejectTimeout: (reason: Error) => void = () => {};
  const expired = new Promise<never>((_, reject) => { rejectTimeout = reject; });
  const timeout = () => {
    clearTimeout(totalTimer);
    rejectTimeout(new Error("The request took too long. Check its status before trying again."));
    controller.abort();
  };
  const arm = () => { clearTimeout(timer); timer = setTimeout(timeout, requestBudget.milliseconds); (timer as unknown as { unref?: () => void }).unref?.(); };
  arm();
  totalTimer = setTimeout(timeout, requestBudget.streamMilliseconds);
  (totalTimer as unknown as { unref?: () => void }).unref?.();
  const finish = () => { clearTimeout(timer); clearTimeout(totalTimer); };
  try {
    let outgoing = init;
    const key = edgeContext()?.ctx.workspaceEdge?.idempotencyKey;
    const method = (init.method ?? (input instanceof Request ? input.method : "GET")).toUpperCase();
    if (key && !["GET", "HEAD", "OPTIONS"].includes(method)) {
      const target = new URL(input instanceof Request ? input.url : input.toString());
      const destinations = [process.env.TANK_URL, process.env.TANK_URL_US, process.env.TANK_URL_ZA].filter(Boolean);
      if (target.pathname.startsWith("/v1/") && destinations.some(value => new URL(value!).origin === target.origin)) {
        const headers = new Headers(init.headers ?? (input instanceof Request ? input.headers : undefined));
        headers.set("Idempotency-Key", key);
        outgoing = { ...init, headers };
      }
    }
    const response = await Promise.race([send(input, { ...outgoing, signal }), expired]);
    if (response.status >= 500) noteUnavailable();
    if ([401, 403].includes(response.status)) noteDenied();
    if (!response.body) { finish(); return response; }
    const reader = response.body.getReader();
    const streaming = response.headers.get("content-type")?.includes("text/event-stream");
    const body = new ReadableStream<Uint8Array>({
      async pull(out) {
        try {
          const chunk = await Promise.race([reader.read(), expired]);
          if (chunk.done) { finish(); out.close(); reader.releaseLock(); }
          else { if (streaming) arm(); out.enqueue(chunk.value); }
        } catch {
          noteUnavailable();
          finish();
          void reader.cancel().catch(() => {});
          out.error(new Error("The response was interrupted. Check its status before trying again."));
        }
      },
      cancel(reason) {
        finish();
        const cancelled = reader.cancel(reason);
        controller.abort();
        return cancelled;
      },
    });
    const result = new Response(body, { status: response.status, statusText: response.statusText, headers: response.headers });
    Object.defineProperties(result, { url: { value: response.url }, redirected: { value: response.redirected }, type: { value: response.type } });
    return result;
  } catch {
    noteUnavailable();
    finish();
    controller.abort();
    // Keep transport failures recognizable by optional bookkeeping callers;
    // configuration/authorization/contract exceptions remain distinct.
    throw new TypeError("The request could not be confirmed. Check its status before trying again.");
  }
}
