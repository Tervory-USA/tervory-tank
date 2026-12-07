import { NextResponse } from "next/server";
import { isWorkspaceOrigin } from "@/lib/workspace-origin";
import { signonRequest } from "../request";
export const dynamic = "force-dynamic";

// The sign-up profile: three yes/no answers that switch matching skills on in Tank.
const ANSWERS = ["ships_across_states", "sells_regulated", "store_checkout_charges_tax"] as const;

export async function GET() {
  return signonRequest("profile", { method: "GET" });
}

export async function PUT(request: Request) {
  if (!isWorkspaceOrigin(request)) return NextResponse.json({ key: "signon.origin_refused" }, { status: 403 });
  if (request.headers.get("content-type")?.split(";")[0].trim() !== "application/json") {
    return NextResponse.json({ key: "signon.invalid_profile" }, { status: 415 });
  }
  let body: Record<string, unknown>;
  try {
    body = await request.json();
  } catch {
    return NextResponse.json({ key: "signon.invalid_profile" }, { status: 400 });
  }
  if (!body || typeof body !== "object" || Object.keys(body).some(key => !ANSWERS.includes(key as typeof ANSWERS[number]))
      || ANSWERS.some(key => typeof body[key] !== "boolean")) {
    return NextResponse.json({ key: "signon.invalid_profile" }, { status: 422 });
  }
  return signonRequest("profile", { method: "PUT", body: JSON.stringify(Object.fromEntries(ANSWERS.map(key => [key, body[key]]))) });
}
