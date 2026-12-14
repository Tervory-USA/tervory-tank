import type { Metadata } from "next";
import { redirect } from "next/navigation";
import { triggerIdentity } from "@/lib/trigger";
import { activeTenant } from "@/lib/tenant";
import { OpliWindow } from "./opli";
import "./opli.css";

export const dynamic = "force-dynamic";
// Installable on its own: Add to Home Screen opens OPLI full screen (Android and iPhone, no store).
export const metadata: Metadata = {
  title: "OPLI · Tervory",
  manifest: "/opli.webmanifest",
  appleWebApp: { capable: true, title: "OPLI", statusBarStyle: "black-translucent" },
};

// OPLI in the browser: pick a repository, ask for a change, approve each edit, publish a pull request.
export default async function OpliPage() {
  const tenant = await triggerIdentity(await activeTenant());
  if (!tenant) redirect("/onboarding");
  return <OpliWindow account={tenant.orgName} />;
}
