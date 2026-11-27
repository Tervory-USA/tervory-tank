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
    const key = error instanceof CommandRequestError && error.code.startsWith("signon.") ? error.code : "signon.products_unavailable";
    return NextResponse.json({ key }, { status, headers });
  }
}
