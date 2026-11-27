import { personalCommandRequest } from "@/lib/tank";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";
type Context = { params: Promise<{ path: string[] }> };

async function handle(request: Request, context: Context): Promise<Response> {
  return personalCommandRequest(request, (await context.params).path);
}

export { handle as GET, handle as POST, handle as PATCH };

export async function DELETE(request: Request, context: Context): Promise<Response> {
  const { path } = await context.params;
  if (path[0] !== "imports") return new Response(null, { status: 405 });
  return personalCommandRequest(request, path);
}
