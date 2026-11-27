import { NextResponse } from "next/server";
import { isWorkspaceOrigin } from "@/lib/workspace-origin";
import { signonRequest } from "../request";
export const dynamic = "force-dynamic";

export async function GET() {
  return signonRequest("products", { method: "GET" });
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
  return signonRequest("products", { method: "POST", body: JSON.stringify(selection) });
}
