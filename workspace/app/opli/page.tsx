import { redirect } from "next/navigation";
import { triggerIdentity } from "@/lib/trigger";
import { activeTenant } from "@/lib/tenant";
import { OpliWindow } from "./opli";
import "./opli.css";

export const dynamic = "force-dynamic";
export const metadata = { title: "OPLI · Tervory" };

// OPLI in the browser: pick a repository, ask for a change, approve each edit, publish a pull request.
export default async function OpliPage() {
  const tenant = await triggerIdentity(await activeTenant());
  if (!tenant) redirect("/onboarding");
  return <OpliWindow account={tenant.orgName} />;
}
