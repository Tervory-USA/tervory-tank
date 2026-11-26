import { currentTenant } from "@/lib/tenant";
import { commandRequest } from "@/lib/tank";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
type Context = {params: Promise<{path:string[]}>};
const id = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";
const methods: Record<string,RegExp> = {
  GET: new RegExp(`^(imports/(status|${id}/(status|preview))|import-library(|/${id}/files/${id}))$`),
  POST: new RegExp(`^imports/(upload|${id}/(upload|confirm))$`),
  DELETE: new RegExp(`^imports/${id}$`),
};

async function handle(request:Request, context:Context) {
  const identity = await currentTenant();
  if (!identity.tenantId || !identity.userId) return new Response(null,{status:401});
  const path = (await context.params).path.join("/");
  if (!methods[request.method]?.test(path)) return new Response(null,{status:404});
  const url = new URL(request.url);
  for (const key of url.searchParams.keys()) {
    const allowed = path === "import-library" ? ["q","kind","offset"] : path.endsWith("/preview") ? ["category","offset"] : [];
    if (!allowed.includes(key)) return new Response(null,{status:400});
  }
  let body: string | undefined;
  if (request.body) {
    if (!request.headers.get("content-type")?.toLowerCase().startsWith("application/json")) return new Response(null,{status:415});
    const chunks: Uint8Array[] = [];
    const reader = request.body.getReader();
    let size = 0;
    try {
      for (;;) {
        const {done,value} = await reader.read();
        if (done) break;
        size += value.length;
        if (size > 2_000_000) return new Response(null,{status:413});
        chunks.push(value);
      }
    } finally { await reader.cancel(); }
    body = Buffer.concat(chunks).toString("utf8");
  }
  const response = await commandRequest({tenantId:identity.tenantId,userId:identity.userId},path + url.search,
    {method:request.method,body,signal:request.signal},{passThroughErrors:true});
  const headers = new Headers({"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff"});
  for (const name of ["Content-Type","Content-Disposition"]) {
    const value = response.headers.get(name);
    if (value) headers.set(name,value);
  }
  return new Response(response.body,{status:response.status,headers});
}
export {handle as GET, handle as POST, handle as DELETE};
