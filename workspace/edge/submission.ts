import { createHash } from "node:crypto";
import { InputError } from "../lib/route-input";
import { edgeContext } from "./runtime";
import type { EdgeEnv } from "./worker";

/** The same exclusive claim as Node's persistent file, using Durable Objects.
 * An uncertain action remains claimed forever; this is not backend replay.
 */
export async function edgeSubmission<T>(tenant: string, user: string, key: string | null, body: unknown, run: () => Promise<T>): Promise<T> {
  if (!key || !/^[a-f0-9-]{36}$/i.test(key)) throw new InputError("Reload the workspace before submitting this task.");
  const env = edgeContext()?.env as EdgeEnv | undefined;
  if (!env?.WORKSPACE_STATE) throw new InputError("Task storage is unavailable. No work was started.", 503);
  const hash = (value: unknown) => createHash("sha256").update(JSON.stringify(value)).digest("hex");
  const scope = hash([tenant, user]);
  const stub = env.WORKSPACE_STATE.get(env.WORKSPACE_STATE.idFromName(scope));
  const url = `https://state/submission/${hash([tenant, user, key])}`;
  const digest = hash(body);
  const claim = await stub.fetch(url, { method: "POST", body: JSON.stringify({ digest }) });
  if (claim.status === 200) return (await claim.json() as { result: T }).result;
  if (claim.status !== 201) throw new InputError("This task was already submitted. Reload tasks to check its status; do not submit it again.", 409);
  const result = await run();
  const saved = await stub.fetch(url, { method: "POST", body: JSON.stringify({ digest, complete: true, result }) });
  if (!saved.ok) throw new Error("The request could not be confirmed. Check its status before trying again.");
  return result;
}
