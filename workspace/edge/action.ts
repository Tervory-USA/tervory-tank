import { edgeContext } from "./runtime";

/** Retain a named business intent, never a Next action closure or its headers.
 * Existing action validation and display errors still run unchanged. Resend
 * goes through a new authenticated request and the original business helper.
 */
export async function waitingAction<T>(path: string, body: BodyInit, run: () => Promise<T>, contentType?: string): Promise<T> {
  try { return await run(); }
  catch (error) {
    const observation = edgeContext()?.ctx.workspaceEdge;
    const status = error && typeof error === "object" && "status" in error ? Number(error.status) : undefined;
    if (observation?.defer && observation.unavailable && !observation.denied && !(status && status >= 400 && status < 500)) {
      const headers = contentType ? { "content-type": contentType } : undefined;
      try { await observation.defer(new Request(new URL(path, "https://app.tervory.com"), { method: "POST", headers, body })); }
      catch { /* Keep the original approved error if durable storage also fails. */ }
    }
    throw error;
  }
}
