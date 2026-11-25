"use server";

import { activeTenant } from "@/lib/tenant";
import { commandRequest } from "@/lib/tank";
import { triggerIdentity } from "@/lib/trigger";

const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i;
async function call(path: string, body?: object) {
  const actor = await triggerIdentity(await activeTenant());
  if (!actor) throw new Error("Sign in required");
  const reply = await commandRequest(actor, path, body ? {method: "POST", body: JSON.stringify(body)} : {});
  if (!reply.ok) throw new Error("Build unavailable");
  return reply.json();
}

export type Build = {id: string; name: string; brief: string; stage: string; canApprove: boolean; result: string | null; build: number | null; url: string | null};
export type BuildPage = {items: Build[]; available: boolean; pages: string[]; more: boolean};

export async function loadBuilds(id?: string, offset = 0): Promise<BuildPage> {
  if ((id && !uuid.test(id)) || !Number.isSafeInteger(offset) || offset < 0) throw new Error("Invalid build");
  return call(id ? `tisan/builds?request_id=${id}` : `tisan/builds?offset=${offset}`);
}

export async function prepareBuild(text: string, pageId?: string): Promise<string> {
  const request = text.trim();
  if (!request || request.length > 16000) throw new Error("Invalid brief");
  const name = request.slice(0, 80);
  const slug = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").slice(0, 60).replace(/^-|-$/g, "") || "site";
  const brand = {colours: {ink: "#001840", paper: "#FFFFFF", accent: "#E80008", line: "#B8BFD0"},
    fonts: {heading: "Jost", body: "Inter"}};
  const thread = await call("threads", {title: name});
  if (!uuid.test(thread.thread_id)) throw new Error("Invalid thread");
  const card = await call(`threads/${thread.thread_id}/actions`, {tool: "tisan.request",
    arguments: {name, slug, request, brand, ...(pageId ? {page_id: pageId} : {})}});
  if (!uuid.test(card.card_id)) throw new Error("Invalid card");
  return card.card_id;
}

export async function confirmBuild(card: string): Promise<string> {
  if (!uuid.test(card)) throw new Error("Invalid card");
  const reply = await call(`cards/${card}`, {action: "confirm"});
  if (reply.tool !== "tisan.request" || reply.status !== "confirmed" || !uuid.test(reply.result?.request_id))
    throw new Error("Confirmation unavailable");
  return reply.result.request_id;
}

export async function approveBuild(id: string, pageId: string) {
  if (!uuid.test(id) || !/^[a-z0-9-]{1,100}$/.test(pageId)) throw new Error("Invalid build");
  const job = await call(`tisan/builds/${id}/approve`, {page_id: pageId});
  if (job.job_id !== id) throw new Error("Build unavailable");
}
