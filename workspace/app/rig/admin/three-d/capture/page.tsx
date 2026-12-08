import { randomUUID } from "node:crypto";
import { rigThreeDRequest } from "@/lib/tank";
import { administrator } from "../server";
import { changeThreeD } from "../actions";
import { CaptureFlow } from "./capture";
import "../three-d.css";

export const dynamic = "force-dynamic";
export const metadata = { title: "Photograph a product · 3D product views · Tervory" };

export default async function Page() {
  let enabled = false, error = "";
  try {
    const identity = await administrator();
    const caps = await (await rigThreeDRequest(identity.tenantId, "capabilities")).json();
    enabled = caps.rig_3d === true;
  } catch { error = "This page could not be loaded. Choose an organisation where you are an administrator, then try again."; }
  return <div className="three-admin">
    <p className="kicker">Rig · 3D product views</p>
    <h1>Photograph a product</h1>
    <p><a href="/rig/admin/three-d/">Back to 3D product views</a></p>
    {error ? <p role="alert" className="three-notice">{error}</p> : null}
    {!error && !enabled ? <section><h2>3D is not available for this organisation</h2><p>Check your add-on in billing.</p></section> : null}
    {enabled ? <CaptureFlow jobId={randomUUID()} action={changeThreeD} /> : null}
  </div>;
}
