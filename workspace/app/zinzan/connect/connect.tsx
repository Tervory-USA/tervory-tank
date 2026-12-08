"use client";
import { useEffect, useRef, useState } from "react";
import { fetchWithDeadline as fetch } from "../../../lib/request";

const SHOP = /^[a-z0-9][a-z0-9-]{0,60}\.myshopify\.com$/;
const CLAIM = /^[A-Za-z0-9_-]{16,128}$/;
type State = "reading" | "ready" | "missing" | "member" | "working" | "done" | "expired" | "error";

// The Shopify app's install sends the merchant here with #shop=…&claim=… (tervory-zinzan #55).
// The claim code is read from the fragment once and taken out of the address bar.
export function ShopifyConnect({ admin }: { admin: boolean }) {
  const [state, setState] = useState<State>("reading");
  const [shop, setShop] = useState("");
  const claim = useRef("");
  useEffect(() => {
    const values = new URLSearchParams(window.location.hash.slice(1));
    const found = (values.get("shop") ?? "").toLowerCase(), code = values.get("claim") ?? "";
    if (window.location.hash) window.history.replaceState(null, "", window.location.pathname);
    if (!SHOP.test(found) || !CLAIM.test(code)) { setState("missing"); return; }
    setShop(found); claim.current = code;
    setState(admin ? "ready" : "member");
  }, [admin]);

  async function connect() {
    setState("working");
    try {
      const response = await fetch("/zinzan/connect/api", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ shop, claim: claim.current }) });
      if (response.ok) { claim.current = ""; setState("done"); return; }
      // Tank: 410 claim_expired (wrong, used or older than 7 days), 422 malformed, 403 not an admin.
      setState(response.status === 410 || response.status === 422 ? "expired" : response.status === 403 ? "member" : "error");
    } catch { setState("error"); }
  }

  return <div className="zz zz-connect">
    <h1 className="zz-title">Connect your Shopify store</h1>
    {state === "reading" && <p role="status">Reading the link from Shopify…</p>}
    {state === "missing" && <section className="zz-connect-card">
      <p>This page finishes the Zin.Zan install from Shopify. Open it from the Zin.Zan app in your Shopify admin and it will bring your store’s details with it.</p>
    </section>}
    {state === "member" && <section className="zz-connect-card">
      <p>Only an owner or admin of this workspace can connect a store. Ask one of them to open the Zin.Zan app in Shopify and finish here.</p>
    </section>}
    {(state === "ready" || state === "working" || state === "error") && <section className="zz-connect-card">
      <p className="zz-connect-shop">{shop}</p>
      <p>Connecting puts the Zin.Zan player on this store, links its products and orders to this workspace, and lets Zin.Zan see paid orders. You can disconnect by removing the app in Shopify.</p>
      {state === "error" && <p className="zz-connect-problem" role="alert">The store could not be connected. Try again.</p>}
      <button type="button" className="zz-connect-go" onClick={() => void connect()} disabled={state === "working"}>{state === "working" ? "Connecting…" : "Connect this store"}</button>
    </section>}
    {state === "expired" && <section className="zz-connect-card">
      <p role="alert">This link has expired or was already used. Install the Zin.Zan app from Shopify again to get a fresh link.</p>
    </section>}
    {state === "done" && <section className="zz-connect-card">
      <p role="status"><strong>{shop}</strong> is connected. Add the Zin.Zan block to your theme in Shopify to show the player.</p>
      <p><a href="/zinzan">Go to Zin.Zan</a></p>
    </section>}
  </div>;
}
