import { NextResponse } from "next/server";
import { auth } from "@/lib/trigger-signin";
import { CommandRequestError, workspaceRequest } from "@/lib/tank";
import { isWorkspaceOrigin } from "@/lib/workspace-origin";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

async function products(init: RequestInit) {
  const principal = await auth();
  const headers = { "Cache-Control": "private, no-store" };
  if (!principal.userId || !principal.tenantId) {
    return NextResponse.json({ key: "signon.signin_required" }, { status: 401, headers });
  }
  try {
    const result = await workspaceRequest({ tenantId: principal.tenantId, userId: principal.userId }, "/signon/products", init);
    return NextResponse.json(result, { headers });
  } catch (error) {
    const status = error instanceof CommandRequestError ? error.status : 503;
    return NextResponse.json({ key: "signon.products_unavailable" }, { status, headers });
  }
}

export async function GET() {
  return products({ method: "GET" });
}

export async function POST(request: Request) {
  if (!isWorkspaceOrigin(request)) return NextResponse.json({ key: "signon.origin_refused" }, { status: 403 });
  if (request.headers.get("content-type")?.split(";")[0].trim() !== "application/json") {
    return NextResponse.json({ key: "signon.invalid_selection" }, { status: 415 });
  }
  let selection: unknown;
  try {
    selection = await request.json();
  } catch {
    return NextResponse.json({ key: "signon.invalid_selection" }, { status: 400 });
  }
  return products({ method: "POST", body: JSON.stringify(selection) });
}
