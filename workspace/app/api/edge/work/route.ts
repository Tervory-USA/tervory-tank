// The optional Worker intercepts this route. Node has no edge waiting ledger.
export async function GET() {
  return Response.json([], { headers: { "Cache-Control": "private, no-store" } });
}
