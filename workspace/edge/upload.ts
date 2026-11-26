import { createHash } from "node:crypto";
import { InputError } from "../lib/route-input";
import type { EdgeEnv } from "./worker";

export type StagedBody = { object: string; digest: string; size: number };

/** Retain Base's existing 80 MiB file limit without buffering its entire body
 * again in the outer Worker. R2 multipart parts stay below 5 MiB in memory.
 */
export async function stageUpload(request: Request, scope: string, env: EdgeEnv, limit = 81 * 1024 * 1024): Promise<StagedBody> {
  if (!request.body) throw new InputError("A request body is required.");
  const object = `${scope}/upload/${crypto.randomUUID()}`;
  const upload = await env.WORKSPACE_UPLOADS.createMultipartUpload(object);
  const reader = request.body.getReader();
  const hash = createHash("sha256");
  const partSize = 5 * 1024 * 1024;
  const parts: { partNumber: number; etag: string }[] = [];
  let size = 0, buffered = 0;
  let chunks: Uint8Array[] = [];
  const flush = async () => {
    if (!buffered) return;
    const bytes = new Uint8Array(buffered);
    let offset = 0;
    for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
    parts.push(await upload.uploadPart(parts.length + 1, bytes.buffer));
    chunks = []; buffered = 0;
  };
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > limit) throw new InputError(limit === 81 * 1024 * 1024 ? "File over 80 MB; split it." : "Upload up to 32 MB at a time.", 413);
      hash.update(value);
      let offset = 0;
      while (offset < value.byteLength) {
        const count = Math.min(partSize - buffered, value.byteLength - offset);
        chunks.push(value.subarray(offset, offset + count));
        offset += count; buffered += count;
        if (buffered === partSize) await flush();
      }
    }
    await flush();
    if (!parts.length) throw new InputError("A request body is required.");
    await upload.complete(parts);
    return { object, digest: hash.digest("hex"), size };
  } catch (error) {
    await upload.abort().catch(() => undefined);
    await reader.cancel().catch(() => undefined);
    throw error;
  } finally { reader.releaseLock(); }
}
