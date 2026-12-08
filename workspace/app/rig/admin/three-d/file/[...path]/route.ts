import { rigThreeDRequest } from "@/lib/tank";
import { administrator } from "../../server";
import { STUDIO_FILES } from "../../studio";

export async function GET(_request: Request, context: { params: Promise<{ path: string[] }> }) {
  try {
    const identity = await administrator();
    const { path } = await context.params;
    const preview = path.length === 2 && path[0] === "draft" && /^[0-9a-f-]{36}$/.test(path[1]);
    // Studio media: /file/studio/<job>/<packshot or turntable file>
    const studio = path.length === 3 && path[0] === "studio" && /^[0-9a-f-]{36}$/.test(path[1]) && STUDIO_FILES.includes(path[2]);
    const name = path.join("/");
    if (!preview && !studio && !["runtime.js", "basis/basis_transcoder.js", "basis/basis_transcoder.wasm"].includes(name)) {
      return new Response("Not found", { status: 404 });
    }
    const response = await rigThreeDRequest(identity.tenantId, preview ? "preview" : studio ? "studio" : "runtime",
      preview ? { id: path[1] } : studio ? { id: path[1], name: path[2] } : { name }, identity.userId);
    const headers: Record<string, string> = { "content-type": response.headers.get("content-type") || "application/octet-stream",
      "cache-control": "private, no-store", "x-content-type-options": "nosniff" };
    if (studio && new URL(_request.url).searchParams.has("download")) headers["content-disposition"] = `attachment; filename="${path[2]}"`;
    return new Response(response.body, { headers });
  } catch { return new Response("The preview could not be opened.", { status: 403, headers: { "cache-control": "no-store" } }); }
}
