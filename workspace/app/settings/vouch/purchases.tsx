"use client";
import { fetchWithDeadline as fetch } from "../../../lib/request";
import { useCallback, useEffect, useState } from "react";
import { SettingsTabs } from "../tabs";

export type VouchAgent = {
  agent: string; monthly_budget_usd: number; auto_approve_usd: number; skill_level: number; frozen: boolean;
  vendors: string[]; committed_this_month_usd: number; left_usd: number;
};
export type Purchase = {
  purchase_id: string; agent: string; vendor: string; amount_usd: number; purpose: string;
  state: "approved" | "held" | "refused" | "paid" | "cancelled"; reason: string; created_at: string;
  paid_usd: number | null; reference: string | null; paid_at: string | null;
};
type Data = { agents: VouchAgent[]; held: Purchase[]; recent: Purchase[] };
type Draft = { agent: string; budget: string; line: string; level: number; vendors: string; isNew: boolean };

const API = "/settings/vouch/api";
const usd = (value: number | null) => value === null ? "—" : `$${value.toFixed(2)}`;
const day = (value: string | null) => value ? new Date(value).toLocaleDateString("en-US", { month: "short", day: "numeric" }) : "—";
const LEVELS = ["Draft", "Checked", "Proven in practice", "Runs as code"];
const STATE: Record<Purchase["state"], string> = { approved: "Approved, not paid yet", held: "Waiting for you", refused: "Refused", paid: "Paid", cancelled: "Cancelled" };
const send = (method: string, body: unknown) => fetch(API, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const blank: Draft = { agent: "", budget: "100.00", line: "5.00", level: 0, vendors: "", isNew: true };

export function AgentPurchases() {
  const [data, setData] = useState<Data | null>(null);
  const [state, setState] = useState<"ready" | "off" | "error">("ready");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [notes, setNotes] = useState<Record<string, string>>({});

  const load = useCallback(async () => {
    setState("ready");
    try {
      const response = await fetch(API, { cache: "no-store" });
      if (response.status === 404) { setState("off"); return; }
      if (!response.ok) throw new Error();
      const body = await response.json();
      if (!Array.isArray(body.agents) || !Array.isArray(body.held) || !Array.isArray(body.recent)) throw new Error();
      setData(body);
    } catch { setState("error"); }
  }, []);
  useEffect(() => { void load(); }, [load]);

  async function run(action: () => Promise<Response>, failure: string, after?: () => void) {
    if (busy) return;
    setBusy(true); setProblem(null);
    try {
      const response = await action();
      if (response.status === 409) { setProblem("Someone already decided this one. The list is up to date now."); await load(); return; }
      if (!response.ok) throw new Error(String(response.status));
      after?.();
      await load();
    } catch (error) {
      setProblem((error as Error).message === "422" ? "Use lower-case names (letters, numbers, dots and dashes) and amounts like 25.00." : failure);
    } finally { setBusy(false); }
  }

  function saveDraft() {
    if (!draft) return;
    const vendors = draft.vendors.split(/[\s,]+/).map(v => v.trim().toLowerCase()).filter(Boolean);
    void run(() => send("PUT", { op: "limits", agent: draft.agent.trim().toLowerCase(), monthly_budget_usd: draft.budget,
      auto_approve_usd: draft.line, skill_level: draft.level, vendors }), "The limits could not be saved. Try again.", () => setDraft(null));
  }
  const decide = (purchase: Purchase, decision: string) => run(() => send("POST", { purchase_id: purchase.purchase_id, decision, note: notes[purchase.purchase_id] ?? "" }),
    "The decision could not be saved. Try again.");

  const recent = (data?.recent ?? []).filter(p => p.state !== "held").slice().reverse();
  return <section className="paid-settings admin-settings">
    <SettingsTabs current="/settings/vouch" />
    <h1>Agent purchases</h1>
    <p>Let your agents buy the paid tools they need, inside limits you set. Small purchases go through on their own; anything larger waits for you here. Your own card or vendor accounts pay. Tervory sets the limits and writes the receipts; it never holds your money.</p>
    {state === "off" ? <div className="paid-panel"><h2>Not switched on yet.</h2><p>Agent purchases arrive when your Tervory workspace goes live.</p></div>
    : state === "error" ? <div className="paid-panel" role="alert"><h2>Something went wrong</h2><button className="primary paid-wide" onClick={() => void load()}>Try again</button></div>
    : data === null ? <div className="paid-panel" role="status"><h2>Loading…</h2>{[1, 2].map(n => <div className="paid-skeleton" key={n} />)}</div>
    : <>
      {problem && <p className="admin-problem" role="alert">{problem}</p>}
      <div className="paid-panel" data-section="held">
        <h2>{data.held.length ? `Waiting for you (${data.held.length})` : "Nothing is waiting for you."}</h2>
        {data.held.map(purchase => <div className="admin-item admin-hold" key={purchase.purchase_id} data-purchase-id={purchase.purchase_id}>
          <div className="admin-head"><h3>{usd(purchase.amount_usd)} · {purchase.vendor}</h3><span className="admin-chip is-held">Waiting</span></div>
          <p>{purchase.agent}: {purchase.purpose}</p>
          <p className="admin-meta">Why it waits: {purchase.reason} · Asked {day(purchase.created_at)}</p>
          <label>Note (optional)<input maxLength={500} value={notes[purchase.purchase_id] ?? ""} onChange={event => setNotes({ ...notes, [purchase.purchase_id]: event.target.value })} /></label>
          <div className="admin-row">
            <button className="primary" disabled={busy} onClick={() => void decide(purchase, "approve")}>Approve once</button>
            <button disabled={busy} onClick={() => void decide(purchase, "approve_vendor")}>Approve and trust this vendor</button>
            <button disabled={busy} onClick={() => void decide(purchase, "refuse")}>Refuse</button>
            <button disabled={busy} onClick={() => void decide(purchase, "freeze")}>Refuse and freeze the agent</button>
          </div>
        </div>)}
      </div>
      <div className="admin-head"><h2>Agents</h2>{!draft && <button className="primary" onClick={() => setDraft(blank)}>Add an agent</button>}</div>
      {draft && <form className="paid-panel" onSubmit={event => { event.preventDefault(); saveDraft(); }}>
        <h2>{draft.isNew ? "New agent limits" : `Limits for ${draft.agent}`}</h2>
        <div className="admin-fields">
          {draft.isNew && <label>Agent name<input required maxLength={64} value={draft.agent} placeholder="research-agent" onChange={event => setDraft({ ...draft, agent: event.target.value })} /></label>}
          <label>Monthly budget (USD)<input required inputMode="decimal" value={draft.budget} onChange={event => setDraft({ ...draft, budget: event.target.value })} /></label>
          <label>Goes through on its own up to (USD)<input required inputMode="decimal" value={draft.line} onChange={event => setDraft({ ...draft, line: event.target.value })} /></label>
          <label>How proven is its work?<select value={draft.level} onChange={event => setDraft({ ...draft, level: Number(event.target.value) })}>
            {LEVELS.map((label, level) => <option key={level} value={level}>{label}</option>)}</select></label>
          <label>Vendors it may use (one per line or comma)<textarea rows={3} value={draft.vendors} placeholder="data.example.com" onChange={event => setDraft({ ...draft, vendors: event.target.value })} /></label>
        </div>
        <p className="admin-meta">Until its work is proven in practice, every purchase waits for you, whatever the amount.</p>
        <div className="admin-row"><button className="primary" disabled={busy} aria-busy={busy}>Save limits</button><button type="button" onClick={() => setDraft(null)}>Cancel</button></div>
      </form>}
      {!data.agents.length ? <div className="paid-panel"><h2>No agents have limits yet.</h2><p>An agent without limits cannot buy anything.</p></div>
      : <div className="admin-list">{data.agents.map(item => <div className="paid-panel admin-item" key={item.agent} data-agent={item.agent}>
        <div className="admin-head"><h3>{item.agent}</h3><span className={`admin-chip ${item.frozen ? "is-held" : ""}`}>{item.frozen ? "Frozen" : LEVELS[item.skill_level] ?? "Draft"}</span></div>
        <div className="admin-meter" aria-label={`${usd(item.committed_this_month_usd)} of ${usd(item.monthly_budget_usd)} used this month`}>
          <span style={{ width: `${Math.min(100, item.monthly_budget_usd ? (item.committed_this_month_usd / item.monthly_budget_usd) * 100 : 0)}%` }} />
        </div>
        <p className="admin-meta">{usd(item.committed_this_month_usd)} of {usd(item.monthly_budget_usd)} this month · {usd(item.left_usd)} left · On its own up to {item.skill_level >= 2 ? usd(item.auto_approve_usd) : "$0.00 until proven"}</p>
        <p className="admin-meta">Vendors: {item.vendors.length ? item.vendors.join(", ") : "none yet"}</p>
        <div className="admin-row">
          <button onClick={() => setDraft({ agent: item.agent, budget: item.monthly_budget_usd.toFixed(2), line: item.auto_approve_usd.toFixed(2), level: item.skill_level, vendors: item.vendors.join("\n"), isNew: false })}>Change limits</button>
          <button disabled={busy} onClick={() => void run(() => send("PUT", { op: "freeze", agent: item.agent, frozen: !item.frozen }), "That could not be saved. Try again.")}>{item.frozen ? "Unfreeze" : "Freeze"}</button>
        </div>
      </div>)}</div>}
      <div className="paid-panel" data-section="recent"><h2>Last 31 days</h2>
        {!recent.length ? <p>No purchases yet.</p>
        : <table className="admin-table"><thead><tr><th>Day</th><th>Agent</th><th>Vendor</th><th>State</th><th>Paid</th></tr></thead>
          <tbody>{recent.map(p => <tr key={p.purchase_id}><td>{day(p.created_at)}</td><td>{p.agent}</td><td>{p.vendor}</td>
            <td title={p.reason}>{STATE[p.state]}{p.reference ? ` · ref ${p.reference}` : ""}</td><td>{p.state === "paid" ? usd(p.paid_usd) : usd(p.amount_usd)}</td></tr>)}</tbody></table>}
      </div>
    </>}
  </section>;
}
