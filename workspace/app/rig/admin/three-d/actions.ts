"use server";

import { randomUUID } from "node:crypto";
import { redirect } from "next/navigation";
import { revalidatePath } from "next/cache";
import { rigThreeDRequest, type RigThreeDOperation } from "@/lib/tank";
import { validPoints, type InfoPoint } from "./info-points";
import { administrator } from "./server";

export async function changeThreeD(form: FormData) {
  let notice = "failed";
  const jobId = String(form.get("jobId") ?? "");
  try {
    const identity = await administrator();
    const operation = String(form.get("operation"));
    if (!["submit", "approve", "mounts", "reset", "finishes"].includes(operation)) throw new Error("Invalid action");
    const text = (key: string) => String(form.get(key) ?? "").trim();
    let payload: Record<string, unknown>;
    if (operation === "submit") {
      const anchors: Record<string, unknown> = {};
      for (const line of text("anchors").split(/\r?\n/).filter(Boolean)) {
        const [name, ...values] = line.split(",").map(value => value.trim());
        if (!name || values.length !== 7 || name in anchors || values.some(value => value === "" || !Number.isFinite(Number(value)))) throw new Error("Invalid point");
        anchors[name] = { position_mm: values.slice(0, 3).map(Number), quaternion: values.slice(3).map(Number) };
      }
      payload = {
        id: text("jobId") || randomUUID(), tenant_id: identity.tenantId, product_id: text("product"),
        source: text("source"), inputs: text("files").split(/\r?\n/).map(name => name.trim()).filter(Boolean)
          .map(name => `${identity.tenantId}/uploads/${name}`),
        dimensions_mm: ["width", "height", "depth"].map(key => Number(text(key))),
        anchors,
        cost_cap_usd: Number(text("limit")), timeout_seconds: 900,
      };
    } else if (operation === "approve") {
      payload = { id: text("id"), ...(text("model_sha256") ? {model_sha256:text("model_sha256")} : {}), review: {
        scale: form.get("scale") === "on", appearance: form.get("appearance") === "on",
        attachment_points: form.get("attachment_points") === "on",
      } };
    } else if (operation === "mounts") {
      payload = Object.fromEntries(["part", "centre", "centre_anchor", "part_anchor"].map(key => [key, text(key)]));
    } else if (operation === "finishes") {
      payload = { product_id: text("product"), finishes: parseFinishes(text("finishes")) };
    } else { payload = { id: text("id") }; }
    await rigThreeDRequest(identity.tenantId, (operation === "finishes" ? "set-finishes" : operation) as RigThreeDOperation, payload, identity.userId);
    notice = operation;
    revalidatePath("/rig/admin/three-d");
  } catch { /* No exception bodies or submitted data are shown or logged. */ }
  // Keep the same submission id after an uncertain response so retry cannot
  // create a second conversion. The server rejects a changed input for that id.
  const retry = notice === "failed" && /^[0-9a-f-]{36}$/.test(jobId) ? `&job=${jobId}` : "";
  redirect(`/rig/admin/three-d?notice=${notice}${retry}`);
}

/** One finish per line: name, #RRGGBB colour, metalness 0-1, roughness 0-1, optional material names split by ";". */
function parseFinishes(value: string) {
  const seen = new Set<string>();
  return value.split(/\r?\n/).map(line => line.trim()).filter(Boolean).map(line => {
    const [name, color, metalness, roughness, materials = ""] = line.split(",").map(part => part.trim());
    const id = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 64);
    if (!name || !id || seen.has(id) || !/^#[0-9a-fA-F]{6}$/.test(color ?? "")) throw new Error("Invalid finish");
    const numbers = [Number(metalness), Number(roughness)];
    if (numbers.some(n => !Number.isFinite(n) || n < 0 || n > 1)) throw new Error("Invalid finish");
    seen.add(id);
    return { id, name, color, metalness: numbers[0], roughness: numbers[1],
      materials: materials.split(";").map(part => part.trim()).filter(Boolean) };
  });
}

export async function saveInfoPoints(id: string, previous: unknown, points: unknown, modelSha256?: string): Promise<boolean> {
  try {
    const identity = await administrator();
    if (!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id) || !validPoints(previous) || !validPoints(points)) return false;
    await rigThreeDRequest(identity.tenantId, "set-info-points", {
      id, previous_info_points: previous, info_points: points,
      ...(modelSha256 ? { model_sha256: modelSha256 } : {}),
    }, identity.userId);
    revalidatePath("/rig/admin/three-d");
    return true;
  } catch { return false; }
}

/** Read the same approved version again without navigating away from an unsaved draft. */
export async function loadInfoPoints(id: string, modelSha256?: string): Promise<InfoPoint[] | null> {
  try {
    const identity = await administrator();
    if (!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id)) return null;
    const dashboard = await (await rigThreeDRequest(identity.tenantId, "dashboard", {}, identity.userId)).json();
    if (!Array.isArray(dashboard.jobs)) return null;
    const job = dashboard.jobs.find((row: { id?: unknown }) => row.id === id);
    if (job?.status !== "approved" || (modelSha256 && job.report?.sha256 !== modelSha256) || !validPoints(job.info_points)) return null;
    return job.info_points;
  } catch { return null; }
}
