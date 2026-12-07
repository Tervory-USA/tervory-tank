import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { triggerIdentity } from "@/lib/trigger";
import { activeTenant } from "@/lib/tenant";
import { isFounder } from "@/lib/admin";
import TriggerShell from "../../trigger/shell";
import { DeveloperKeys } from "./keys";
import "../../trigger/trigger.css";
import "../paid-steps/settings.css";
import "../settings-admin.css";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Developer keys · Tervory" };

export default async function DevelopersPage() {
  const identity = await triggerIdentity(await activeTenant());
  if (!identity) notFound();
  if (!isFounder(identity.userId) && !identity.tenantAdmin) notFound();
  return <TriggerShell title="Workspace"><DeveloperKeys /></TriggerShell>;
}
