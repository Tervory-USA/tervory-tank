import { APP_WORKSPACE_HOST } from "../lib/product-hosts";

export function registrationHeaders(request: Request, headers: Headers, ingress: string | undefined) {
  headers.delete("x-signon-ingress");
  const url = new URL(request.url);
  if (url.protocol === "https:" && url.host === APP_WORKSPACE_HOST && url.pathname === "/sign-up/submit" &&
      request.method === "POST" && ingress && headers.get("cf-connecting-ip") && !headers.has("cf-worker")) {
    headers.set("x-signon-ingress", ingress);
  }
}
