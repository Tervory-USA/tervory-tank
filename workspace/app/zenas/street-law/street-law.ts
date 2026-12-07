/**
 * Street Law (South Africa, civil only): the screens' pure rules. No imports from the app, so
 * node --test reads it as it is. The room (Tervory-AI/tervory-zenas, core/street_law*.py) owns
 * every decision: triage, consent, criminal refusal, who may answer, assign, hand over and
 * release. These screens only show what it returns.
 */

export const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export const CASE_ACTIONS = ["answer", "assign", "handover", "release"] as const;
export type CaseAction = (typeof CASE_ACTIONS)[number];

/** The room's own legal notice (agents/zenas/core/service.py), shown with every answer. */
export const LEGAL_NOTICE = "Zenas provides legal information, not legal advice.";

export type Source = {
  citation: string;
  quote: string;
  url: string;
  version_date?: string;
  attribution?: string;
  licence?: string;
};
export type Answer = { text: string; sources: Source[] };
export type CaseStatus = "queued" | "answered" | "handed_over";
export type CaseRow = {
  id: string;
  question: string;
  status: CaseStatus;
  assigned_to: string | null;
  released: boolean;
  reviewed: boolean;
  answer: Answer | null;
};
export type Volunteer = { user_id: string; can_review: boolean };
export type Day = {
  id: string;
  name: string;
  volunteers: Volunteer[];
  queued: CaseRow[];
  answered: CaseRow[];
  handed_over: CaseRow[];
};

/** Which room route a Workspace call may reach. Anything else is refused before Tank is asked. */
export function roomPath(method: string, segments: readonly string[]): string | null {
  const [first, session, part, caseId, action] = segments;
  if (first !== "sessions") return null;
  if (segments.length === 1) return method === "POST" ? "street-law/sessions" : null;
  if (!session || !UUID.test(session)) return null;
  const base = `street-law/sessions/${session.toLowerCase()}`;
  if (segments.length === 2) return method === "GET" ? base : null;
  if (segments.length === 3) {
    return method === "POST" && (part === "questions" || part === "volunteers") ? `${base}/${part}` : null;
  }
  if (part !== "questions" || !caseId || !UUID.test(caseId)) return null;
  const one = `${base}/questions/${caseId.toLowerCase()}`;
  if (segments.length === 4) return method === "GET" ? one : null;
  if (segments.length === 5 && method === "POST" && (CASE_ACTIONS as readonly string[]).includes(action ?? "")) {
    return `${one}/${action}`;
  }
  return null;
}

/** The fields each room route accepts; the Workspace adds tenant_id and home_region itself. */
export function cleanBody(path: string, body: Record<string, unknown>): Record<string, unknown> | null {
  const text = (value: unknown, max: number) => typeof value === "string" && value.trim() && value.length <= max;
  if (path === "street-law/sessions") return text(body.name, 200) ? { name: String(body.name).trim() } : null;
  if (path.endsWith("/questions")) {
    if (!text(body.question, 8000)) return null;
    return { question: String(body.question), victim_civil_claim: body.victim_civil_claim === true };
  }
  if (path.endsWith("/volunteers")) {
    if (!text(body.user_id, 200)) return null;
    const admission = typeof body.admission_no === "string" ? body.admission_no.trim() : "";
    if (admission.length > 200) return null;
    return { user_id: String(body.user_id).trim(), admission_no: admission, remove: body.remove === true };
  }
  if (path.endsWith("/assign")) return text(body.user_id, 200) ? { user_id: String(body.user_id).trim() } : null;
  if (path.endsWith("/release")) return body.confirmed === true ? { confirmed: true } : null;
  if (path.endsWith("/answer") || path.endsWith("/handover")) return {};
  return null;
}

/** The room's refusal, in plain words. Its own sentences (criminal refusal, consent) pass as written. */
export function refusal(status: number, detail: unknown): string {
  const said = typeof detail === "string" ? detail : "";
  if (said === "needs the South Africa region") return "Street Law runs for South African workspaces only.";
  if (said === "founder required") return "Only the founder can start a Street Law day.";
  if (said === "session organizer required" || said === "organizer membership is fixed") {
    return "Only this day's organiser can change the volunteer list.";
  }
  if (said === "volunteer required") return "You are not on this day's volunteer list.";
  if (said === "reviewer required") return "Only a reviewer with an admission number, or the founder, can release an answer.";
  if (said === "human review required") return "Tick the box to confirm you checked the answer and its sources.";
  if (said === "assignment refused") return "That assignment is not allowed.";
  if (said === "answer already released") return "This answer was already released.";
  if (said === "question is not queued") return "This question is no longer in the queue.";
  if (said === "no answer awaiting review") return "There is no answer waiting for review.";
  if (said === "answer changed; review required") return "The answer changed. Check it again before release.";
  if (said === "session full") return "This day has reached 1,000 questions.";
  if (said === "invalid question" || said === "invalid volunteer" || said === "invalid session") return "Check what you typed and try again.";
  // The criminal refusal and the consent requirement are the room's own sentences.
  if (status === 403 && said.length > 0 && said.length <= 300 && /^[A-Z]/.test(said)) return said;
  if (status === 401 || status === 404) return "Not found, or you do not have access.";
  return "Zenas could not be reached. Nothing was changed. Try again.";
}

export const STATUS_LABEL: Record<CaseStatus, string> = {
  queued: "In the queue",
  answered: "Answer waiting for review",
  handed_over: "Handed to a volunteer",
};

/** What a person sees about their own question. A draft is never shown before release. */
export function clientLine(row: Pick<CaseRow, "status" | "released">): string {
  if (row.released) return "Your answer was checked by a reviewer and released.";
  if (row.status === "handed_over") return "A volunteer will talk to you about this question.";
  if (row.status === "answered") return "A reviewer is checking the answer before you see it.";
  return "Your question is in the queue.";
}

export const DAY_GROUPS: { key: "queued" | "answered" | "handed_over"; title: string; empty: string }[] = [
  { key: "queued", title: "Queue", empty: "No questions are waiting." },
  { key: "answered", title: "Answered", empty: "No answers yet." },
  { key: "handed_over", title: "Handed over", empty: "Nothing has been handed over." },
];

/** The day's state for the three columns, so a bad room answer shows an error, not an empty day. */
export function readDay(value: unknown): Day | null {
  if (!value || typeof value !== "object") return null;
  const day = value as Record<string, unknown>;
  const rows = (key: string) => Array.isArray(day[key]) ? (day[key] as CaseRow[]) : null;
  const queued = rows("queued"), answered = rows("answered"), handed = rows("handed_over");
  if (typeof day.id !== "string" || typeof day.name !== "string" || !queued || !answered || !handed
      || !Array.isArray(day.volunteers)) return null;
  return { id: day.id, name: day.name, volunteers: day.volunteers as Volunteer[], queued, answered, handed_over: handed };
}
