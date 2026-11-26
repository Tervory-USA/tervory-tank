export type Catalogue = {
  current: "organisation" | "products" | "store";
  managed: boolean;
  terms_version: string | null;
  products: { agent: string; active: boolean; self_serve: boolean }[];
};

export function productWording(catalogue: Catalogue): Record<string, string> | null {
  try {
    const all = JSON.parse(process.env.CLIENT_SIGNON_APPROVED_WORDING ?? "{}");
    const keys = ["organisation", "products", "continue", "accept_terms", "terms", "store", "products_unavailable",
      "catalogue", "connected", "pending", "done", "needs_attention", "added", "updated", "rejected", "context_unavailable", "refresh",
      "team", "first_name", "last_name", "email", "role", "member", "org_admin", "invite", "check_email",
      "invite_unavailable", ...catalogue.products.map(p => "product." + p.agent)];
    if (keys.some(k => typeof all["signon." + k] !== "string" || !all["signon." + k].trim())) return null;
    return Object.fromEntries(keys.map(k => [k, all["signon." + k]]));
  } catch {
    return null;
  }
}
