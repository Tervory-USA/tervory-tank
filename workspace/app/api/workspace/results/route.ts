import { NextResponse } from "next/server";
import { currentTenant } from "@/lib/tenant";
import { CommandRequestError, workspaceRequest } from "@/lib/tank";
import { workspacePageQuery } from "@/lib/workspace-page-query";

export const runtime = "nodejs";

export async function GET(request: Request) {
  try {
    const identity = await currentTenant();
    return NextResponse.json(await workspaceRequest(identity, "/results" + workspacePageQuery(request)), { headers: { "cache-control": "private, no-store" } });
  } catch (error) {
    return NextResponse.json({error: "The results could not be read."},
      {status: error instanceof CommandRequestError ? error.status : 502});
  }
}
