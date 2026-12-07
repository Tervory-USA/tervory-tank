import { socialCallback } from "@/lib/trigger-social-callback";

export const dynamic = "force-dynamic";

export function GET(request: Request) {
  return socialCallback("linkedin", request);
}
