import { NextResponse } from "next/server";
import { auth } from "@/lib/trigger-signin";
import { CommandRequestError, workspaceRequest } from "@/lib/tank";


export async function signonRequest(path: string, init: RequestInit) {
  const principal = await auth();
  const headers = { "Cache-Control": "private, no-store" };
  if (!principal.userId || !principal.tenantId) {
    return NextResponse.json({ key: "signon.signin_required" }, { status: 401, headers });
  }
  try {
    const result = await workspaceRequest({ tenantId: principal.tenantId, userId: principal.userId }, "/signon/" + path, init);
    return NextResponse.json(result, { headers });
  } catch (error) {
    const status = error instanceof CommandRequestError ? error.status : 503;
    return NextResponse.json({ key: "signon.products_unavailable" }, { status, headers });
  }
}
