import { rigThreeDUpload } from "@/lib/tank";
import { administrator } from "../server";

const NAME = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\.(jpg|jpeg|png)$/i;
const LIMIT = 20_000_000;

/** One capture photo from the capture page. Administrators only; the Rig room checks the image. */
export async function POST(request: Request) {
  try {
    const identity = await administrator();
    const name = new URL(request.url).searchParams.get("name") ?? "";
    if (!NAME.test(name)) return Response.json({ saved: false, error: "Use a simple file name ending in .jpg or .png." }, { status: 422 });
    const declared = Number(request.headers.get("content-length") ?? "0");
    if (declared > LIMIT) return Response.json({ saved: false, error: "Photos must be at most 20 MB." }, { status: 413 });
    const photo = await request.arrayBuffer();
    if (!photo.byteLength || photo.byteLength > LIMIT) return Response.json({ saved: false, error: "Photos must be at most 20 MB." }, { status: 413 });
    await rigThreeDUpload(identity.tenantId, name, photo, identity.userId);
    return Response.json({ saved: true, name }, { headers: { "cache-control": "no-store" } });
  } catch {
    // No exception bodies or photo data are shown or logged.
    return Response.json({ saved: false, error: "The photo could not be saved. Check your connection and try again." },
      { status: 400, headers: { "cache-control": "no-store" } });
  }
}
