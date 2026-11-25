import { NextResponse } from "next/server";
import { currentTenant } from "@/lib/tenant";
import { CommandRequestError, workspaceRequest } from "@/lib/tank";
import { workspacePageQuery } from "@/lib/workspace-page-query";
import { listTasksWithMemory } from "@/lib/workspace-gates";

export const runtime = "nodejs";

export async function GET(request: Request) {
  try {
    const identity = await currentTenant();
    const board = await workspaceRequest(identity, "/tasks" + workspacePageQuery(request));
    // Preserve the previous board read's opt-in completion checkpoint. Cursor
    // continuations are read-only, and the unchanged gate enforces ownership.
    if (process.env.WORKSPACE_MEMORY_ENABLED === "true" && !new URL(request.url).searchParams.has("cursor")) {
      await listTasksWithMemory(identity.tenantId, identity.userId);
    }
    return NextResponse.json(board, { headers: { "cache-control": "private, no-store" } });
  } catch (error) {
    return NextResponse.json({error: "The results could not be read."},
      {status: error instanceof CommandRequestError ? error.status : 502});
  }
}
