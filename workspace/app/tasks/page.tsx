"use client";

import { fetchWithDeadline as fetch } from "../../lib/request";
import { useCallback, useEffect, useRef, useState } from "react";
import { FeedbackButtons } from "../feedback-buttons";
import "./tasks.css";
import { TaskReceipt } from "./receipt";
import { readBoard, type Status, type Task } from "./board";

const COLUMNS: { status: Status; label: string }[] = [
  { status: "queued", label: "Queued" },
  { status: "running", label: "Running" },
  { status: "delivered", label: "Delivered" },
  { status: "unverified", label: "Unverified" },
  { status: "failed", label: "Failed" },
];

const KINDS = [
  { value: "tier0.answer", label: "Quick answer" },
  { value: "tier0.draft", label: "Draft a message" },
  { value: "reason.brief", label: "Brief analysis" },
];

export default function TasksPage() {
  const submitting = useRef(false), refreshing = useRef(false);
  const pendingTitle = useRef("");
  const boardIds = useRef<Set<string> | null>(null), pendingBefore = useRef<Set<string> | null>(null);
  const [submissionUnknown, setSubmissionUnknown] = useState(false);
  const focusedTask = useRef<string | null>(null);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [title, setTitle] = useState("");
  const [request, setRequest] = useState("");
  const [kind, setKind] = useState(KINDS[0].value);
  const [inProgress, setBusy] = useState(false);
  const busy = inProgress || submissionUnknown;
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const refresh = useCallback(async () => {
    if (refreshing.current) return;
    refreshing.current = true;
    setLoading(true);
    try {
      const next = await readBoard(fetch);
      setTasks(next); setError(null);
      const before = pendingBefore.current;
      // Older history with the same title cannot confirm a new submission.
      if (pendingTitle.current && before && next.some(task => task.title === pendingTitle.current && !before.has(task.id))) {
        pendingTitle.current = ""; pendingBefore.current = null; setSubmissionUnknown(false); setTitle(""); setRequest("");
      }
      boardIds.current = new Set(next.map(task => task.id));
    } catch { setError("Something went wrong"); }
    finally { refreshing.current = false; setLoading(false); }
  }, []);

  // Load once, then poll while anything is still moving.
  useEffect(() => {
    refresh();
  }, [refresh]);
  useEffect(() => {
    const moving = tasks.some((t) => t.status === "queued" || t.status === "running");
    if (!moving) return;
    const id = setInterval(refresh, 2500);
    return () => clearInterval(id);
  }, [tasks, refresh]);

  // Dashboard deep links arrive before the asynchronous task list has rendered.
  useEffect(() => {
    const focusTask = () => {
      if (!window.location.hash.startsWith("#task-") || focusedTask.current === window.location.hash) return;
      let id: string;
      try { id = decodeURIComponent(window.location.hash.slice(1)); } catch { return; }
      const target = document.getElementById(id);
      if (target) {
        focusedTask.current = window.location.hash;
        target.scrollIntoView({ block: "center" });
        target.focus({ preventScroll: true });
      }
    };
    focusTask();
    window.addEventListener("hashchange", focusTask);
    return () => window.removeEventListener("hashchange", focusTask);
  }, [tasks]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (submitting.current || submissionUnknown) return;
    if (!title.trim() || !request.trim()) {
      setError("Add a title and what you need done.");
      return;
    }
    pendingTitle.current = title.trim();
    pendingBefore.current = boardIds.current;
    submitting.current = true;
    setBusy(true);
    setError(null);
    let definitelyRejected = false;
    try {
      const res = await fetch("/api/tasks", {
        method: "POST",
        headers: { "content-type": "application/json", "Idempotency-Key": crypto.randomUUID() },
        body: JSON.stringify({ title, request, task_type: kind }),
      });
      definitelyRejected = !res.ok && res.status < 500 && res.status !== 409;
      const data = await res.json();
      if (!res.ok && data.retry_safe === true) definitelyRejected = true;
      if (!res.ok) throw new Error(data.error ?? `HTTP ${res.status}`);
      if (data.confirmation_required === true && typeof data.thread_id === "string") {
        window.location.assign(`/chats?thread=${encodeURIComponent(data.thread_id)}`);
        return;
      }
      setTitle("");
      setRequest("");
      await refresh();
    } catch (err) {
      setSubmissionUnknown(!definitelyRejected);
      setError(err instanceof Error ? err.message : "Something went wrong");
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  return (
    <div className="tasks-page">
      <h1>Tasks</h1>
      {loading && <p role="status">Loading…</p>}
      {!loading && !error && !tasks.length && <><p className="empty">No work yet</p><TaskReceipt cost={null} baseline={null} ledgerId={null} /></>}
      {submissionUnknown && <p role="status">The task could not be confirmed. Reload tasks to check whether it was created. Do not submit it again.</p>}
      <form onSubmit={submit} className="task-form">
        <label htmlFor="task-title">Title</label>
        <input
          id="task-title"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder="Short title, e.g. Pricing email to a supplier"
          maxLength={200}
          disabled={busy}
        />
        <label htmlFor="task-request">What you need</label>
        <textarea
          id="task-request"
          value={request}
          onChange={(e) => setRequest(e.target.value)}
          placeholder="What do you need done?"
          rows={4}
          disabled={busy}
        />
        <div className="task-form-row">
          <label htmlFor="task-kind">Kind</label>
          <select id="task-kind" value={kind} onChange={(e) => setKind(e.target.value)} disabled={busy}>
            {KINDS.map((k) => (
              <option key={k.value} value={k.value}>{k.label}</option>
            ))}
          </select>
          <button type="submit" disabled={busy}>
            {inProgress ? "Queueing…" : "Add task"}
          </button>
        </div>
        {error && <p className="err" role="alert">{error} <button type="button" disabled={loading} onClick={() => void refresh()}>Try again</button></p>}
      </form>

      <div className="board">
        {COLUMNS.map((col) => {
          const items = tasks.filter((t) => t.status === col.status);
          return (
            <section key={col.status} className="col">
              <h2>
                {col.label} <span className="count">{items.length}</span>
              </h2>
              {items.length === 0 && <p className="empty">—</p>}
              {items.map((t) => (
                <article id={`task-${t.id}`} tabIndex={-1} key={t.id} className={`card ${t.status}`}>
                  <header>
                    <b>{t.title}</b>
                    <span className="kind">{KINDS.find((k) => k.value === t.task_type)?.label ?? t.task_type}</span>
                  </header>
                  {["delivered", "unverified"].includes(t.status) && t.result !== null && <p className="result">{t.result}</p>}
                  {t.feedback_note && <blockquote className="result">{t.feedback_note}</blockquote>}
                  {t.status === "failed" && <p className="err">{t.error ?? "Failed"}</p>}
                  <TaskReceipt cost={t.cost_pending ? null : t.cost_usd} baseline={null} ledgerId={t.ledger_id} />
                  {t.latency_ms !== null && (
                    <div className="meta">
                      {t.latency_ms} ms
                    </div>
                  )}
                  {t.status === "delivered" && t.ledger_id && (
                    <div className="meta">
                      <FeedbackButtons ledgerId={t.ledger_id} initial={t.feedback ?? null} />
                    </div>
                  )}
                </article>
              ))}
            </section>
          );
        })}
      </div>
    </div>
  );
}
