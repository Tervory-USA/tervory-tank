"use client";
import { fetchWithDeadline as fetch } from "../../../lib/request";
import { useCallback, useEffect, useState } from "react";
import { SettingsTabs } from "../tabs";

export type DeveloperKey = {
  key_id: string; name: string; region: string; created_at: string; last_used_at: string | null; revoked_at: string | null;
  monthly_budget_usd: number; spent_this_month_usd: number; left_usd: number;
};
export type KeyReceipt = { at: string; task_type: string; model?: string; tokens_in: number; tokens_out: number; cost_usd: number | null };

const API = "/settings/developers/api";
const usd = (value: number) => `$${value.toFixed(2)}`;
const day = (value: string | null) => value ? new Date(value).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" }) : "Never";
const KIND: Record<string, string> = { "tier0.answer": "Answer", "tier0.draft": "Draft" };
const send = (method: string, body: unknown) => fetch(API, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

export function DeveloperKeys() {
  const [keys, setKeys] = useState<DeveloperKey[] | null>(null);
  const [state, setState] = useState<"ready" | "off" | "error">("ready");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [amount, setAmount] = useState("50.00");
  const [made, setMade] = useState<{ name: string; key: string } | null>(null);
  const [copied, setCopied] = useState(false);
  const [editing, setEditing] = useState<string | null>(null);
  const [newBudget, setNewBudget] = useState("");
  const [revoking, setRevoking] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [receipts, setReceipts] = useState<KeyReceipt[] | "error" | null>(null);

  const load = useCallback(async () => {
    setState("ready"); setKeys(null);
    try {
      const response = await fetch(API, { cache: "no-store" });
      if (response.status === 404) { setState("off"); return; }
      if (!response.ok) throw new Error();
      const body = await response.json();
      if (!Array.isArray(body)) throw new Error();
      setKeys(body);
    } catch { setState("error"); }
  }, []);
  useEffect(() => { void load(); }, [load]);

  async function run(action: () => Promise<Response>, failure: string, after?: (body: any) => void) {
    if (busy) return;
    setBusy(true); setProblem(null);
    try {
      const response = await action();
      if (!response.ok) throw new Error(String(response.status));
      after?.(await response.json());
      await load();
    } catch (error) {
      setProblem((error as Error).message === "422" ? "Check the name and the amount, then try again." : failure);
    } finally { setBusy(false); }
  }

  async function showReceipts(keyId: string) {
    if (open === keyId) { setOpen(null); return; }
    setOpen(keyId); setReceipts(null);
    try {
      const response = await fetch(`${API}?receipts=${keyId}`, { cache: "no-store" });
      if (!response.ok) throw new Error();
      const body = await response.json();
      setReceipts(Array.isArray(body.receipts) ? body.receipts.slice().reverse() : "error");
    } catch { setReceipts("error"); }
  }

  const live = (keys ?? []).filter(key => !key.revoked_at);
  const revoked = (keys ?? []).filter(key => key.revoked_at);
  return <section className="paid-settings admin-settings">
    <SettingsTabs current="/settings/developers" />
    <h1>Developer keys</h1>
    <p>Give your own apps and scripts a key to Tervory. Each key has a monthly budget; when it is spent, the key stops until next month. Every call lands in your ledger with a receipt.</p>
    {state === "off" ? <div className="paid-panel"><h2>Not switched on yet.</h2><p>Developer keys arrive when your Tervory workspace goes live.</p></div>
    : state === "error" ? <div className="paid-panel" role="alert"><h2>Something went wrong</h2><button className="primary paid-wide" onClick={() => void load()}>Try again</button></div>
    : keys === null ? <div className="paid-panel" role="status"><h2>Loading…</h2>{[1, 2].map(n => <div className="paid-skeleton" key={n} />)}</div>
    : <>
      {made && <div className="paid-panel admin-once" role="status">
        <h2>Your new key for {made.name}</h2>
        <p>Copy it now. This is the only time it is shown; we keep only a fingerprint of it.</p>
        <code className="admin-key">{made.key}</code>
        <div className="admin-row">
          <button className="primary" onClick={() => { void navigator.clipboard?.writeText(made.key).then(() => setCopied(true)); }}>{copied ? "Copied" : "Copy key"}</button>
          <button onClick={() => { setMade(null); setCopied(false); }}>I have saved it</button>
        </div>
      </div>}
      <form className="paid-panel" onSubmit={event => { event.preventDefault(); void run(() => send("POST", { name, monthly_budget_usd: amount }), "The key could not be made. Try again.", body => { if (typeof body.key === "string") { setMade({ name: body.name, key: body.key }); setCopied(false); setName(""); } }); }}>
        <h2>Make a key</h2>
        <div className="admin-fields">
          <label>Name<input value={name} maxLength={100} required placeholder="For example: Order sync" onChange={event => setName(event.target.value)} /></label>
          <label>Monthly budget (USD)<input value={amount} inputMode="decimal" required pattern="\d{1,6}(\.\d{1,2})?" onChange={event => setAmount(event.target.value)} /></label>
        </div>
        <button className="primary paid-wide" disabled={busy} aria-busy={busy}>Make key</button>
      </form>
      {problem && <p className="admin-problem" role="alert">{problem}</p>}
      {!live.length ? <div className="paid-panel"><h2>No keys yet.</h2><p>Make one above when an app of yours needs to call Tervory.</p></div>
      : <div className="admin-list">{live.map(key => <div className="paid-panel admin-item" key={key.key_id} data-key-id={key.key_id}>
        <div className="admin-head"><h3>{key.name}</h3><span className="admin-chip">{key.region === "za" ? "South Africa" : "United States"}</span></div>
        <div className="admin-meter" aria-label={`${usd(key.spent_this_month_usd)} of ${usd(key.monthly_budget_usd)} spent this month`}>
          <span style={{ width: `${Math.min(100, key.monthly_budget_usd ? (key.spent_this_month_usd / key.monthly_budget_usd) * 100 : 0)}%` }} />
        </div>
        <p className="admin-meta">{usd(key.spent_this_month_usd)} of {usd(key.monthly_budget_usd)} this month · {usd(key.left_usd)} left · Made {day(key.created_at)} · Last used {day(key.last_used_at)}</p>
        {editing === key.key_id ? <form className="admin-row" onSubmit={event => { event.preventDefault(); void run(() => send("PUT", { key_id: key.key_id, monthly_budget_usd: newBudget }), "The budget could not be saved. Try again.", () => setEditing(null)); }}>
          <label>New monthly budget (USD)<input value={newBudget} inputMode="decimal" required pattern="\d{1,6}(\.\d{1,2})?" onChange={event => setNewBudget(event.target.value)} /></label>
          <button className="primary" disabled={busy}>Save budget</button><button type="button" onClick={() => setEditing(null)}>Cancel</button>
        </form>
        : revoking === key.key_id ? <div className="admin-row"><p>Revoke this key? Apps using it stop at once. This cannot be undone.</p>
          <button className="primary" disabled={busy} onClick={() => void run(() => send("DELETE", { key_id: key.key_id }), "The key could not be revoked. Try again.", () => setRevoking(null))}>Revoke key</button>
          <button onClick={() => setRevoking(null)}>Keep it</button></div>
        : <div className="admin-row">
          <button onClick={() => void showReceipts(key.key_id)} aria-expanded={open === key.key_id}>{open === key.key_id ? "Hide receipts" : "Receipts"}</button>
          <button onClick={() => { setEditing(key.key_id); setNewBudget(key.monthly_budget_usd.toFixed(2)); }}>Change budget</button>
          <button onClick={() => setRevoking(key.key_id)}>Revoke</button>
        </div>}
        {open === key.key_id && (receipts === null ? <p role="status">Loading receipts…</p>
          : receipts === "error" ? <p role="alert">Receipts could not be loaded.</p>
          : !receipts.length ? <p>No calls with this key yet.</p>
          : <table className="admin-table"><thead><tr><th>When</th><th>Work</th><th>Tokens in / out</th><th>Cost</th></tr></thead>
            <tbody>{receipts.map((row, n) => <tr key={n}><td>{day(row.at)}</td><td>{KIND[row.task_type] ?? "Work"}</td><td>{row.tokens_in} / {row.tokens_out}</td><td>{row.cost_usd === null ? "AI was used" : usd(row.cost_usd)}</td></tr>)}</tbody></table>)}
      </div>)}</div>}
      {revoked.length > 0 && <details className="paid-panel"><summary>Revoked keys ({revoked.length})</summary>
        <ul className="admin-plain">{revoked.map(key => <li key={key.key_id}>{key.name} · revoked {day(key.revoked_at)}</li>)}</ul></details>}
      <div className="paid-panel"><h2>Using a key</h2>
        <p>Send <code>POST https://tank.tervory.com/v1/developer/route</code> (South Africa keys: <code>za.tervory.com</code>) with the header <code>Authorization: Bearer</code> and your key, and a body of <code>{"{\"task\": \"answer\", \"messages\": [...]}"}</code>. Tervory picks the model. Your receipts are at <code>GET /v1/developer/receipts</code> on the same host.</p>
      </div>
    </>}
  </section>;
}
