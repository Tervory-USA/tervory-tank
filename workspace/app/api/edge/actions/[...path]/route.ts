import { currentTenant } from "@/lib/tenant";
import { uploadVaultFiles } from "@/lib/tank";
import { bodyBytes, jsonInput, routeFailure } from "@/lib/route-input";
import { confirmTrigger, proposeTrigger } from "@/app/trigger/actions";

const vaults = { base: ["base.vault", "base"], lab: ["lab.vault", "market_lab"], tiger: ["tiger.vault", "tiger"], zenas: ["zenas.vault", "zenas"] } as const;

export async function POST(request: Request, context: { params: Promise<{ path: string[] }> }) {
  if (request.headers.get("origin") !== new URL(request.url).origin) return new Response(null, { status: 403 });
  try {
    const actor = await currentTenant();
    const { path } = await context.params;
    if (path.length === 3 && path[0] === "vaults" && path[2] === "files" && Object.hasOwn(vaults, path[1])) {
      const [vault, squad] = vaults[path[1] as keyof typeof vaults];
      const bytes = await bodyBytes(request, 32 * 1024 * 1024 + 256000);
      const form = await new Request(request.url, { method: "POST", headers: request.headers, body: bytes as BodyInit }).formData();
      await uploadVaultFiles(vault, squad, actor.tenantId, actor.userId, form);
      return Response.json({ ok: true });
    }
    if (path.length === 2 && path[0] === "trigger") {
      const body = await jsonInput(request);
      if (path[1] === "propose" && typeof body.tool === "string" && body.arguments && typeof body.arguments === "object" && !Array.isArray(body.arguments)) {
        return Response.json(await proposeTrigger(body.tool, body.arguments as Record<string, unknown>));
      }
      if (path[1] === "confirm" && typeof body.thread === "string" && typeof body.card === "string" && ["confirm", "cancel"].includes(String(body.action))) {
        return Response.json(await confirmTrigger(body.thread, body.card, body.action as "confirm" | "cancel"));
      }
    }
    return new Response(null, { status: 400 });
  } catch (error) { return routeFailure(error); }
}
