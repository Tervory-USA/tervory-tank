import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { triggerIdentity } from "@/lib/trigger";
import { activeTenant } from "@/lib/tenant";
import { isFounder } from "@/lib/admin";
import { ShopifyConnect } from "./connect";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Connect your Shopify store · Tervory" };

export default async function ConnectPage() {
  const identity = await triggerIdentity(await activeTenant());
  if (!identity) notFound();
  return <ShopifyConnect admin={isFounder(identity.userId) || identity.tenantAdmin} />;
}
