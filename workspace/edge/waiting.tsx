"use client";

import { useEffect, useRef, useState } from "react";
import { useSession } from "next-auth/react";

type Item = { id: string; path: string; state: "waiting" | "sending"; returnTo: string; label: string };

/** Empty on Node and when there is no waiting work; no normal page changes. */
export function WaitingWork() {
  const [items, setItems] = useState<Item[]>([]);
  const { data } = useSession();
  const principal = (data as { principal?: { userId: string; orgId: string } } | null)?.principal;
  const owner = principal ? JSON.stringify([principal.userId, principal.orgId]) : "";
  const active = useRef(owner);
  active.current = owner;
  const [listOwner, setListOwner] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function refresh() {
    const expected = active.current;
    if (!expected) { setItems([]); return; }
    try {
      const response = await fetch("/api/edge/work", { cache: "no-store", signal: AbortSignal.timeout(8000) });
      if (response.ok) {
        const rows = await response.json() as Item[];
        if (expected === active.current) { setItems(rows); setListOwner(expected); }
      }
      else if (expected === active.current && [401, 403, 404].includes(response.status)) setItems([]);
    } catch { /* Keep this user's current list on a transient browser failure. */ }
  }
  useEffect(() => {
    setItems([]);
    setError("");
    setBusy(false);
    void refresh();
    const timer = setInterval(() => { void refresh(); }, 15000);
    return () => clearInterval(timer);
  }, [owner]);
  if (!items.length || listOwner !== owner) return null;
  return <aside aria-label="Queued" role="status"><h2>Queued</h2>
    <p>The request could not be confirmed. Check its status before trying again.</p>
    {error && <p role="alert">{error}</p>}
    {items.map(item => <div key={item.id}>
      <a href={item.returnTo}>
        {item.path.startsWith("/chats/") || item.path === "/api/chat" ? "Chats" : item.path.includes("/files") || item.path === "/api/base" ? "Files" : item.path === "/api/tasks" || item.path.startsWith("/market-lab/") ? "Tasks" : "Paid steps"}
      </a>{item.label && <span>{item.label}</span>}
      {item.state === "sending" ? <span>OUTCOME UNKNOWN</span> : <button type="button" disabled={busy} onClick={async () => {
        const expected = active.current;
        // Recover file results into the original composer, not another chat.
        if (item.path.includes("/attachments") && window.location.pathname + window.location.search !== item.returnTo) { window.location.assign(item.returnTo); return; }
        setBusy(true); setError("");
        try {
          const response = await fetch(`/api/edge/work/${item.id}/resend`, { method: "POST", signal: AbortSignal.timeout(900000) });
          const stream = response.headers.get("content-type")?.includes("text/event-stream");
          const result = stream ? (await response.text(), null) : await response.json().catch(() => null);
          if (expected !== active.current) return;
          if (!response.ok) { setError(result?.error ?? "The request could not be confirmed. Check its status before trying again."); return; }
          if (item.path.includes("/attachments") && result) window.dispatchEvent(new CustomEvent("workspace-work-recovered", { detail: { path: item.path, result } }));
          else if (typeof result?.thread_id === "string") window.location.assign(`/chats?thread=${encodeURIComponent(result.thread_id)}`);
          else window.location.assign(item.returnTo);
        } catch { if (expected === active.current) setError("The request could not be confirmed. Check its status before trying again."); }
        finally { await refresh(); setBusy(false); }
      }}>Try again</button>}
    </div>)}
  </aside>;
}
