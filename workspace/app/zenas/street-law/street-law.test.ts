import assert from "node:assert/strict";
import { test } from "node:test";
import { cleanBody, clientLine, readDay, refusal, roomPath } from "./street-law.ts";

const S = "11111111-1111-4111-8111-111111111111";
const Q = "22222222-2222-4222-8222-222222222222";

test("only the room's Street Law routes are reachable", () => {
  assert.equal(roomPath("POST", ["sessions"]), "street-law/sessions");
  assert.equal(roomPath("GET", ["sessions"]), null);
  assert.equal(roomPath("GET", ["sessions", S]), `street-law/sessions/${S}`);
  assert.equal(roomPath("POST", ["sessions", S, "questions"]), `street-law/sessions/${S}/questions`);
  assert.equal(roomPath("POST", ["sessions", S, "volunteers"]), `street-law/sessions/${S}/volunteers`);
  assert.equal(roomPath("GET", ["sessions", S, "questions", Q]), `street-law/sessions/${S}/questions/${Q}`);
  for (const action of ["answer", "assign", "handover", "release"]) {
    assert.equal(roomPath("POST", ["sessions", S, "questions", Q, action]), `street-law/sessions/${S}/questions/${Q}/${action}`);
    assert.equal(roomPath("GET", ["sessions", S, "questions", Q, action]), null);
  }
  assert.equal(roomPath("POST", ["sessions", S, "questions", Q, "delete"]), null);
  assert.equal(roomPath("GET", ["sessions", "../matters"]), null);
  assert.equal(roomPath("GET", ["matters"]), null);
});

test("bodies carry only the fields each route takes, never a founder flag", () => {
  assert.deepEqual(cleanBody("street-law/sessions", { name: " Day ", founder: true }), { name: "Day" });
  assert.deepEqual(cleanBody(`street-law/sessions/${S}/questions`, { question: "My deposit?", victim_civil_claim: "yes" }),
    { question: "My deposit?", victim_civil_claim: false });
  assert.equal(cleanBody(`street-law/sessions/${S}/questions`, { question: "   " }), null);
  assert.deepEqual(cleanBody(`street-law/sessions/${S}/volunteers`, { user_id: "u1", remove: true }),
    { user_id: "u1", admission_no: "", remove: true });
  assert.equal(cleanBody(`street-law/sessions/${S}/questions/${Q}/release`, {}), null, "release needs the explicit tick");
  assert.deepEqual(cleanBody(`street-law/sessions/${S}/questions/${Q}/release`, { confirmed: true }), { confirmed: true });
  assert.deepEqual(cleanBody(`street-law/sessions/${S}/questions/${Q}/handover`, { tenant_id: "x" }), {});
});

test("the room's own refusals pass through; other faults say nothing was changed", () => {
  const criminal = "Refused. Zenas does not do criminal law. Ask a criminal lawyer in that jurisdiction.";
  assert.equal(refusal(403, criminal), criminal);
  const consent = "A current consent is required before a matter can be opened.";
  assert.equal(refusal(403, consent), consent);
  assert.equal(refusal(403, "needs the South Africa region"), "Street Law runs for South African workspaces only.");
  assert.match(refusal(403, "reviewer required"), /admission number/);
  assert.match(refusal(503, "Traceback secret"), /Nothing was changed/);
  assert.match(refusal(404, "not_found"), /do not have access/);
});

test("a person never sees a draft as their answer", () => {
  assert.match(clientLine({ status: "answered", released: false }), /reviewer is checking/);
  assert.match(clientLine({ status: "handed_over", released: false }), /volunteer/);
  assert.match(clientLine({ status: "answered", released: true }), /released/);
});

test("a broken room answer is an error, not an empty day", () => {
  assert.equal(readDay({ id: S, name: "Day" }), null);
  const day = readDay({ id: S, name: "Day", volunteers: [], queued: [], answered: [], handed_over: [] });
  assert.equal(day?.queued.length, 0);
});
