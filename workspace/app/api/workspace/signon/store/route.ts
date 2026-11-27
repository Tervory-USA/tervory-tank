import { signonRequest } from "../request";

export const dynamic = "force-dynamic";

export async function GET() {
  return signonRequest("store-status", { method: "GET" });
}
