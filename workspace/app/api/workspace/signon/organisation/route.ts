import { isWorkspaceOrigin } from "@/lib/workspace-origin";
import { signonRequest } from "../request";

export async function POST(request: Request) {
  if (!isWorkspaceOrigin(request)) return Response.json({ key: "signon.origin_refused" }, { status: 403 });
  return signonRequest("organisation", { method: "POST" });
}
