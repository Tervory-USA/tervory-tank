"use client";
import { fetchWithDeadline as fetch } from "../../../lib/request";
import { useCallback, useEffect, useState } from "react";
import { SettingsTabs } from "../tabs";

// Wording from the founder's sign-up profile brief (6 Dec 2026). The group-site questions only
// show when Tank marks this workspace as a group site; clients can never set that themselves.
type Answers = { ships_across_states: boolean; sells_regulated: boolean; store_checkout_charges_tax: boolean };
type Profile = Answers & { group_owned: boolean };
const API = "/api/workspace/signon/profile";

function Question({ id, label, help, value, onChange }: { id: string; label: string; help: string; value: boolean; onChange: (value: boolean) => void }) {
  return <div className="paid-panel profile-question" data-question={id}>
    <h2 id={`q-${id}`}>{label}</h2>
    <p>{help}</p>
    <div className="paid-modes" role="group" aria-labelledby={`q-${id}`}>
      {[true, false].map(option => <button type="button" key={String(option)} aria-pressed={value === option} onClick={() => onChange(option)}>{option ? "Yes" : "No"}</button>)}
    </div>
  </div>;
}

export function BusinessProfile() {
  const [profile, setProfile] = useState<Profile | null>(null);
  const [answers, setAnswers] = useState<Answers | null>(null);
  const [state, setState] = useState<"ready" | "error">("ready");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<"saved" | "waiting" | "admin" | "failed" | null>(null);

  const load = useCallback(async () => {
    setState("ready"); setProfile(null);
    try {
      const response = await fetch(API, { cache: "no-store" });
      if (!response.ok) throw new Error();
      const body = await response.json();
      if (["ships_across_states", "sells_regulated", "store_checkout_charges_tax", "group_owned"].some(key => typeof body[key] !== "boolean")) throw new Error();
      setProfile(body);
      setAnswers({ ships_across_states: body.ships_across_states, sells_regulated: body.sells_regulated, store_checkout_charges_tax: body.store_checkout_charges_tax });
    } catch { setState("error"); }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const set = (patch: Partial<Answers>) => { if (answers) { setAnswers({ ...answers, ...patch }); setResult(null); } };
  async function save() {
    if (!answers || busy) return;
    setBusy(true); setResult(null);
    try {
      // A "no" to other states makes the checkout question moot; it is saved as no.
      const body = { ...answers, store_checkout_charges_tax: answers.ships_across_states && answers.store_checkout_charges_tax };
      const response = await fetch(API, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      if (response.status === 403) { setResult("admin"); return; }
      if (!response.ok) throw new Error();
      const saved = await response.json();
      setResult(Array.isArray(saved.waiting) && saved.waiting.length ? "waiting" : "saved");
      setAnswers(body);
    } catch { setResult("failed"); }
    finally { setBusy(false); }
  }

  return <section className="paid-settings admin-settings">
    <SettingsTabs current="/settings/profile" />
    <h1>Business profile</h1>
    <p>Your answers switch on the extra steps your business needs. You can change them at any time.</p>
    {state === "error" ? <div className="paid-panel" role="alert"><h2>Something went wrong</h2><button className="primary paid-wide" onClick={() => void load()}>Try again</button></div>
    : !profile || !answers ? <div className="paid-panel" role="status"><h2>Loading…</h2><div className="paid-skeleton" /></div>
    : <form className="profile-form" onSubmit={event => { event.preventDefault(); void save(); }}>
      <Question id="sells_regulated" label="Do you sell items with age, licence or state rules?"
        help="We'll add the extra checkout steps your brand needs. You can switch them off at any time."
        value={answers.sells_regulated} onChange={value => set({ sells_regulated: value })} />
      {profile.group_owned && <>
        <Question id="ships_across_states" label="Do you sell to customers in other US states?"
          help="We'll estimate sales tax for each state and tell you when your sales mean you need to register there."
          value={answers.ships_across_states} onChange={value => set({ ships_across_states: value })} />
        {answers.ships_across_states && <Question id="store_checkout_charges_tax" label="Does your store's checkout already charge sales tax?"
          help="If it does, we only estimate and report; we never add tax to an order."
          value={answers.store_checkout_charges_tax} onChange={value => set({ store_checkout_charges_tax: value })} />}
        <p className="admin-meta">Estimate only. You or your accountant confirm and file.</p>
      </>}
      <button className="primary paid-wide" disabled={busy} aria-busy={busy}>Save answers</button>
      {result === "saved" && <p role="status"><strong>Saved.</strong></p>}
      {result === "waiting" && <p role="status"><strong>Saved.</strong> We'll switch this on as soon as it's ready.</p>}
      {result === "admin" && <p className="admin-problem" role="alert">Only an organisation admin can change these answers.</p>}
      {result === "failed" && <p className="admin-problem" role="alert">Your answers could not be saved. Try again.</p>}
    </form>}
  </section>;
}
