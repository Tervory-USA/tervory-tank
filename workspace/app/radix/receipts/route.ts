import {NextResponse} from "next/server";
import {currentTenant} from "@/lib/tenant";
import {radixReceipts} from "@/lib/tank";
export const runtime = "nodejs";
export async function GET(request: Request) {
  let identity;
  try { identity = await currentTenant(); }
  catch { return NextResponse.json({error: "Sign in and choose your workspace to use Radix."}, {status:401}); }
  try {
    return NextResponse.json(await radixReceipts(identity, request.signal), {headers:{"cache-control":"private, no-store"}});
  } catch {
    return NextResponse.json({error:"Radix could not reach your records. Please try again."}, {status:502, headers:{"cache-control":"no-store"}});
  }
}
