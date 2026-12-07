"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import {
  DAY_GROUPS, LEGAL_NOTICE, STATUS_LABEL, UUID, clientLine, readDay,
  type Answer, type CaseRow, type Day,
} from "./street-law";

type Result<T> = { ok: true; data: T } | { ok: false; message: string };
const API = "/api/zenas/street-law/";

async function call<T>(path: string, body?: Record<string, unknown>): Promise<Result<T>> {
  try {
    const response = await fetch(API + path, body
      ? { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body), cache: "no-store" }
      : { cache: "no-store" });
    const data = await response.json().catch(() => null) as (T & { message?: string }) | null;
    if (!response.ok || !data) {
      return { ok: false, message: typeof data?.message === "string" ? data.message : "Zenas could not be reached. Nothing was changed. Try again." };
    }
    return { ok: true, data };
  } catch {
    return { ok: false, message: "Zenas could not be reached. Nothing was changed. Try again." };
  }
}

function Loading({ what }: { what: string }) {
  return <p className="sl-loading" role="status" aria-live="polite">{what}</p>;
}

function Problem({ message, retry }: { message: string; retry?: () => void }) {
  return <div className="sl-error" role="alert">
    <p>{message}</p>
    {retry && <button type="button" className="sl-secondary" onClick={retry}>Try again</button>}
  </div>;
}

export function StartDay() {
  const router = useRouter();
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return <form className="sl-card" onSubmit={async (event) => {
    event.preventDefault();
    setBusy(true); setError("");
    const result = await call<{ id: string }>("sessions", { name });
    setBusy(false);
    if (!result.ok) return setError(result.message);
    router.push(`/zenas/street-law/${result.data.id}`);
  }}>
    <h2>Start a Street Law day</h2>
    <p>You will be the organiser. Add volunteers once the day is open, then share the question link.</p>
    <label htmlFor="sl-day-name">Name of the day</label>
    <input id="sl-day-name" value={name} maxLength={200} required onChange={(e) => setName(e.target.value)}
      placeholder="For example: Khayelitsha clinic, Saturday" />
    <button type="submit" className="sl-primary" disabled={busy || !name.trim()}>{busy ? "Starting…" : "Start the day"}</button>
    {error && <Problem message={error} />}
  </form>;
}

export function OpenDay() {
  const router = useRouter();
  const [value, setValue] = useState("");
  const id = value.trim().split("/").filter(Boolean).find((part) => UUID.test(part)) ?? "";
  return <form className="sl-card" onSubmit={(event) => { event.preventDefault(); if (id) router.push(`/zenas/street-law/${id}`); }}>
    <h2>Open a day</h2>
    <p>Paste the link or code your organiser shared.</p>
    <label htmlFor="sl-day-open">Day link or code</label>
    <input id="sl-day-open" value={value} onChange={(e) => setValue(e.target.value)} />
    <div className="sl-row">
      <button type="submit" className="sl-secondary" disabled={!id}>Open the volunteer view</button>
      <button type="button" className="sl-secondary" disabled={!id} onClick={() => router.push(`/zenas/street-law/${id}/ask`)}>Ask a question</button>
    </div>
    {value.trim() && !id && <p className="sl-note">That is not a Street Law day link.</p>}
  </form>;
}

function Sources({ answer }: { answer: Answer }) {
  return <section className="sl-sources" aria-label="Sources">
    <h3>Sources</h3>
    <ol>
      {answer.sources.map((source, index) => <li key={`${source.url}-${index}`}>
        <blockquote>“{source.quote}”</blockquote>
        <p><a href={source.url} target="_blank" rel="noreferrer noopener">{source.citation}</a>
          {source.version_date && <> · version of {source.version_date}</>}</p>
      </li>)}
    </ol>
    <p className="sl-notice">{LEGAL_NOTICE}</p>
  </section>;
}

function useDay(session: string) {
  const [day, setDay] = useState<Day | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const load = useCallback(async () => {
    setLoading(true); setError("");
    const result = await call<unknown>(`sessions/${session}`);
    setLoading(false);
    if (!result.ok) return setError(result.message);
    const read = readDay(result.data);
    if (!read) return setError("Zenas could not be reached. Nothing was changed. Try again.");
    setDay(read);
  }, [session]);
  useEffect(() => { void load(); }, [load]);
  return { day, error, loading, load };
}

function CaseCard({ session, row, day, organiser, me, reload }: {
  session: string; row: CaseRow; day: Day; organiser: boolean; me: string; reload: () => void;
}) {
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [assignee, setAssignee] = useState(row.assigned_to ?? "");
  const act = async (action: string, body: Record<string, unknown> = {}) => {
    setBusy(action); setError("");
    const result = await call(`sessions/${session}/questions/${row.id}/${action}`, body);
    setBusy("");
    if (!result.ok) return setError(result.message);
    reload();
  };
  const open = !row.released;
  return <li className="sl-case">
    <p className="sl-question">{row.question}</p>
    <p className="sl-meta">
      {row.released ? "Released" : STATUS_LABEL[row.status]}
      {row.assigned_to ? <> · with {row.assigned_to === me ? "you" : row.assigned_to}</> : <> · not assigned</>}
    </p>
    <div className="sl-row">
      {row.status === "queued" && <button type="button" className="sl-secondary" disabled={!!busy} onClick={() => act("answer")}>
        {busy === "answer" ? "Finding the law…" : "Prepare answer"}</button>}
      {row.status === "answered" && <Link className="sl-secondary" href={`/zenas/street-law/${session}/q/${row.id}`}>Review answer</Link>}
      {open && !organiser && !row.assigned_to && <button type="button" className="sl-secondary" disabled={!!busy}
        onClick={() => act("assign", { user_id: me })}>Take this question</button>}
      {open && row.status !== "handed_over" && <button type="button" className="sl-secondary" disabled={!!busy}
        onClick={() => act("handover")}>Hand over to a volunteer</button>}
    </div>
    {open && organiser && <div className="sl-row">
      <label htmlFor={`sl-assign-${row.id}`} className="sl-inline">Assign to</label>
      <select id={`sl-assign-${row.id}`} value={assignee} onChange={(e) => setAssignee(e.target.value)}>
        <option value="">Choose a volunteer</option>
        {day.volunteers.map((v) => <option key={v.user_id} value={v.user_id}>{v.user_id === me ? "You" : v.user_id}</option>)}
      </select>
      <button type="button" className="sl-secondary" disabled={!!busy || !assignee || assignee === row.assigned_to}
        onClick={() => act("assign", { user_id: assignee })}>Assign</button>
    </div>}
    {error && <Problem message={error} />}
  </li>;
}

function Volunteers({ session, day, organiser, me, reload }: { session: string; day: Day; organiser: boolean; me: string; reload: () => void }) {
  const [user, setUser] = useState("");
  const [admission, setAdmission] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const change = async (body: Record<string, unknown>) => {
    setBusy(true); setError("");
    const result = await call(`sessions/${session}/volunteers`, body);
    setBusy(false);
    if (!result.ok) return setError(result.message);
    setUser(""); setAdmission(""); reload();
  };
  return <section className="sl-card" aria-label="Volunteers">
    <h2>Volunteers</h2>
    <ul className="sl-people">
      {day.volunteers.map((v) => <li key={v.user_id}>
        <span>{v.user_id === me ? "You" : v.user_id}</span>
        <span className="sl-meta">{v.can_review ? "Can release answers" : "Can prepare and hand over"}</span>
        {organiser && v.user_id !== me && <button type="button" className="sl-secondary" disabled={busy}
          onClick={() => change({ user_id: v.user_id, remove: true })}>Withdraw access</button>}
      </li>)}
    </ul>
    {organiser && <form className="sl-add" onSubmit={(e) => { e.preventDefault(); void change({ user_id: user, admission_no: admission }); }}>
      <label htmlFor="sl-vol-user">Volunteer’s sign-in user id</label>
      <input id="sl-vol-user" value={user} maxLength={200} required onChange={(e) => setUser(e.target.value)} />
      <label htmlFor="sl-vol-adm">Admission number (only for reviewers)</label>
      <input id="sl-vol-adm" value={admission} maxLength={200} onChange={(e) => setAdmission(e.target.value)} />
      <button type="submit" className="sl-secondary" disabled={busy || !user.trim()}>Add volunteer</button>
    </form>}
    {error && <Problem message={error} />}
  </section>;
}

export function DayView({ session, me, founder }: { session: string; me: string; founder: boolean }) {
  const { day, error, loading, load } = useDay(session);
  const [copied, setCopied] = useState(false);
  if (loading && !day) return <Loading what="Loading the day…" />;
  if (error && !day) return <>
    <Problem message={error} retry={load} />
    <p><Link href={`/zenas/street-law/${session}/ask`}>Ask a question on this day instead</Link></p>
  </>;
  if (!day) return null;
  const organiser = founder && day.volunteers.some((v) => v.user_id === me);
  const total = day.queued.length + day.answered.length + day.handed_over.length;
  const askLink = typeof window === "undefined" ? `/zenas/street-law/${session}/ask` : `${window.location.origin}/zenas/street-law/${session}/ask`;
  return <>
    <header className="sl-head">
      <h1>{day.name}</h1>
      <div className="sl-row">
        <button type="button" className="sl-secondary" onClick={async () => {
          try { await navigator.clipboard.writeText(askLink); setCopied(true); } catch { setCopied(false); }
        }}>{copied ? "Link copied" : "Copy the question link"}</button>
        <button type="button" className="sl-secondary" onClick={load} disabled={loading}>{loading ? "Refreshing…" : "Refresh"}</button>
      </div>
    </header>
    {error && <Problem message={error} retry={load} />}
    {total === 0 && <p className="sl-note">No questions yet. Share the question link with the people you are helping today.</p>}
    <div className="sl-groups">
      {DAY_GROUPS.map((group) => <section key={group.key} className="sl-card" aria-label={group.title}>
        <h2>{group.title} <span className="sl-count">{day[group.key].length}</span></h2>
        {day[group.key].length === 0 ? <p className="sl-note">{group.empty}</p> : <ul className="sl-cases">
          {day[group.key].map((row) => <CaseCard key={row.id} session={session} row={row} day={day}
            organiser={organiser} me={me} reload={load} />)}
        </ul>}
      </section>)}
    </div>
    <Volunteers session={session} day={day} organiser={organiser} me={me} reload={load} />
  </>;
}

export function AskForm({ session }: { session: string }) {
  const [question, setQuestion] = useState("");
  const [victim, setVictim] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [sent, setSent] = useState<{ id: string; status: CaseRow["status"] } | null>(null);
  if (sent) return <section className="sl-card" aria-live="polite">
    <h2>Your question was sent</h2>
    <p>{clientLine({ status: sent.status, released: false })}</p>
    <p className="sl-notice">{LEGAL_NOTICE}</p>
    <div className="sl-row">
      <Link className="sl-primary" href={`/zenas/street-law/${session}/q/${sent.id}`}>See your question</Link>
      <button type="button" className="sl-secondary" onClick={() => { setSent(null); setQuestion(""); setVictim(false); }}>Ask another question</button>
    </div>
  </section>;
  return <form className="sl-card" onSubmit={async (event) => {
    event.preventDefault();
    setBusy(true); setError("");
    const result = await call<{ id: string; status: CaseRow["status"] }>(`sessions/${session}/questions`,
      { question, victim_civil_claim: victim });
    setBusy(false);
    if (!result.ok) return setError(result.message);
    setSent(result.data);
  }}>
    <h2>Ask a question</h2>
    <p>Street Law helps with everyday civil questions in South Africa, such as rental deposits, wages and faulty goods. It does not help with criminal matters.</p>
    <label htmlFor="sl-question">Your question</label>
    <textarea id="sl-question" rows={6} maxLength={8000} required value={question} onChange={(e) => setQuestion(e.target.value)} />
    <label className="sl-check">
      <input type="checkbox" checked={victim} onChange={(e) => setVictim(e.target.checked)} />
      I was harmed and want to ask about my own civil claim, such as compensation
    </label>
    <p className="sl-note">Names, ID numbers and contact details are removed before your question is stored.</p>
    <button type="submit" className="sl-primary" disabled={busy || !question.trim()}>{busy ? "Sending…" : "Send question"}</button>
    {busy && <Loading what="Sending your question…" />}
    {error && <Problem message={error} />}
    {error && <p className="sl-note">Your question was not sent.</p>}
  </form>;
}

export function QuestionView({ session, question }: { session: string; question: string }) {
  const [row, setRow] = useState<CaseRow | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState("");
  const [actionError, setActionError] = useState("");
  const load = useCallback(async () => {
    setLoading(true); setError("");
    const result = await call<CaseRow>(`sessions/${session}/questions/${question}`);
    setLoading(false);
    if (!result.ok) return setError(result.message);
    setRow(result.data);
  }, [session, question]);
  useEffect(() => { void load(); }, [load]);
  const act = async (action: "release" | "handover") => {
    setBusy(action); setActionError("");
    const result = await call<CaseRow>(`sessions/${session}/questions/${question}/${action}`, action === "release" ? { confirmed: true } : {});
    setBusy("");
    if (!result.ok) return setActionError(result.message);
    setRow(result.data);
  };
  if (loading && !row) return <Loading what="Loading the question…" />;
  if (error && !row) return <Problem message={error} retry={load} />;
  if (!row) return null;
  const draft = row.answer && !row.released;
  return <article className="sl-card">
    <h2>Question</h2>
    <p className="sl-question">{row.question}</p>
    <p className="sl-meta">{row.released ? "Released" : STATUS_LABEL[row.status]}</p>
    {!row.answer && <p>{clientLine(row)}</p>}
    {row.answer && <>
      <h2>{draft ? "Answer waiting for review" : "Answer"}</h2>
      {draft && <p className="sl-note">Only volunteers can see this draft. The person asking sees it after a reviewer releases it.</p>}
      <div className="sl-answer">{row.answer.text}</div>
      <Sources answer={row.answer} />
    </>}
    {draft && <div className="sl-review">
      <label className="sl-check">
        <input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} />
        I checked the answer against each source, and it fits this question
      </label>
      <div className="sl-row">
        <button type="button" className="sl-primary" disabled={!checked || !!busy} onClick={() => act("release")}>
          {busy === "release" ? "Releasing…" : "Release to the person asking"}</button>
        <button type="button" className="sl-secondary" disabled={!!busy} onClick={() => act("handover")}>
          {busy === "handover" ? "Handing over…" : "Hand over to a volunteer instead"}</button>
      </div>
      {actionError && <Problem message={actionError} />}
    </div>}
    <p><Link href={`/zenas/street-law/${session}`}>Back to the day</Link></p>
  </article>;
}
