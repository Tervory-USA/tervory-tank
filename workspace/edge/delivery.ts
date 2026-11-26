import type { EdgeEnv } from "./worker";

type Message = { body: unknown; ack(): void; retry(): void };

/** Tickets are opaque locators, not caller-supplied identity or permission.
 * Resolve the ticket in its tenant controller; that controller resolves the
 * registered user ledger. Actual dispatch requires a fresh authenticated
 * manual request and Tank's current access checks (no verified auto contracts).
 */
export async function consume(batch: { messages: Message[] }, env: EdgeEnv) {
  await Promise.all(batch.messages.map(async message => {
    const envelope = message.body;
    if (!envelope || typeof envelope !== "object" || Object.keys(envelope).length !== 1 || !("id" in envelope) || typeof envelope.id !== "string") { message.ack(); return; }
    const ticket = /^([a-f0-9]{64})\.([a-f0-9-]{36})$/i.exec(envelope.id);
    if (!ticket) { message.ack(); return; }
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      const controller = env.WORKSPACE_TENANTS.get(env.WORKSPACE_TENANTS.idFromString(ticket[1]));
      const result = await Promise.race([
        controller.fetch(`https://tenant/deliver/${ticket[2]}`, { method: "POST", signal: AbortSignal.timeout(5000) }),
        new Promise<never>((_, reject) => { timer = setTimeout(() => reject(new Error("Queue delivery deadline")), 5000); }),
      ]);
      if (result.ok) message.ack(); else message.retry();
    } catch { message.retry(); }
    finally { clearTimeout(timer); }
  }));
}
