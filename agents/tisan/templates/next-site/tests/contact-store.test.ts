import { beforeEach, expect, test } from "vitest";

import { POST } from "../app/api/contact/route";
import { handle } from "../lib/contact-store";
import { localD1 } from "./d1";

const submission = "3f1c2a4e-1b2c-4d3e-8f40-5a6b7c8d9e0f";
const fields = { submission, name: "Visitor", email: "visitor@example.invalid", message: "Hello" };
let db = localD1();

beforeEach(() => {
  db = localD1();
});

const request = (body: Record<string, string>, peer = "192.0.2.1") =>
  new Request("http://site.invalid/api/contact", {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded", "cf-connecting-ip": peer },
    body: new URLSearchParams(body).toString(),
  });

test("an enquiry is saved once in D1 and replays safely", async () => {
  expect((await handle(request(fields), db)).status).toBe(202);
  expect((await handle(request(fields), db)).status).toBe(202);
  expect((await handle(request({ ...fields, message: "Changed" }), db)).status).toBe(409);
  const rows = db.raw.prepare("SELECT submission, name, email, message FROM enquiries").all();
  expect(rows).toEqual([
    { submission, name: "Visitor", email: "visitor@example.invalid", message: "Hello" },
  ]);
});

test("bad enquiries, robots and a missing database are refused", async () => {
  expect((await handle(request({ ...fields, website: "spam" }), db)).status).toBe(400);
  expect((await handle(request({ ...fields, email: "nope" }), db)).status).toBe(400);
  expect((await handle(request({ ...fields, submission: "x" }), db)).status).toBe(400);
  expect((await handle(request(fields), null)).status).toBe(503);
  expect((await POST(request(fields))).status).toBe(503);
  const json = new Request("http://site.invalid/api/contact", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: "{}",
  });
  expect((await handle(json, db)).status).toBe(415);
});

test("contact and quote limits are counted separately per sender", async () => {
  for (let n = 0; n < 10; n++) {
    const id = `3f1c2a4e-1b2c-4d3e-8f40-5a6b7c8d9e${String(n).padStart(2, "0")}`;
    expect((await handle(request({ ...fields, submission: id }), db)).status).toBe(202);
  }
  const late = { ...fields, submission: "3f1c2a4e-1b2c-4d3e-8f40-5a6b7c8d9eff" };
  expect((await handle(request(late), db)).status).toBe(429);
  expect((await handle(request(late, "192.0.2.2"), db)).status).toBe(202);
  const quotes = db.raw.prepare("SELECT count(*) AS n FROM visits WHERE form='quote'").get();
  expect(Number(quotes?.n)).toBe(0);
});
