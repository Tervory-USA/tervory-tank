import { redirect } from "next/navigation";
import { auth } from "@/lib/trigger-signin";
import { workspaceRequest } from "@/lib/tank";
import { OrganisationSwitcher } from "../../trigger-signin-provider";
import { productWording, type Catalogue } from "./model";
import { Selection } from "./selection";

export const dynamic = "force-dynamic";

export default async function ClientSignon() {
  if (process.env.CLIENT_SIGNON_REGISTRATION_ENABLED !== "true") redirect("/onboarding");
  const actor = await auth();
  if (!actor.tenantId || !actor.userId) redirect("/sign-in");
  const state = await workspaceRequest<Catalogue>({ tenantId: actor.tenantId, userId: actor.userId }, "/signon/products");
  const words = productWording(state);
  const terms = URL.canParse(process.env.CLIENT_SIGNON_TERMS_URL ?? "") ? new URL(process.env.CLIENT_SIGNON_TERMS_URL!) : null;
  if (!words || terms?.protocol !== "https:" || terms.username || terms.password || terms.search || terms.hash) redirect("/onboarding");
  return <Selection catalogue={state} words={words} termsUrl={terms.href} organisation={<OrganisationSwitcher />} />;
}
