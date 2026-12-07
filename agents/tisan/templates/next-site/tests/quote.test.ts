import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";

import { afterEach, beforeEach, expect, test } from "vitest";

import { POST } from "../app/api/quote/route";
import { checkQuote, outcomeOf, WORDS } from "../app/quote/fields";
import site from "../lib/enquiry-site.json";

const submission = "3f1c2a4e-1b2c-4d3e-8f40-5a6b7c8d9e0f";
const valid = {
  submission,
  contact: {
    name: "Visitor",
    email: "visitor@example.invalid",
    phone: "",
    company: "",
    reply_method: "email",
  },
  items: [{ type: "product", description: "Placeholder product", quantity: 2, notes: "" }],
};
let folder = "";

beforeEach(() => {
  folder = mkdtempSync(join(tmpdir(), "quote-"));
  process.env.TISAN_ENQUIRY_DIR = folder;
});
afterEach(() => {
  delete process.env.TISAN_ENQUIRY_DIR;
  rmSync(folder, { recursive: true, force: true });
});

const post = (body: unknown, type = "application/json") =>
  POST(
    new Request("http://site.invalid/api/quote", {
      method: "POST",
      headers: { "content-type": type },
      body: typeof body === "string" ? body : JSON.stringify(body),
    }),
  );

test("the rules match the quote store's limits", () => {
  expect(checkQuote(valid)).toEqual({
    submission,
    contact: { name: "Visitor", email: "visitor@example.invalid", reply_method: "email" },
    items: [{ type: "product", description: "Placeholder product", quantity: 2 }],
  });
  const bad = [
    { ...valid, submission: "not-a-uuid" },
    { ...valid, contact: { ...valid.contact, name: "x".repeat(121) } },
    { ...valid, contact: { ...valid.contact, email: "not an email" } },
    { ...valid, contact: { ...valid.contact, reply_method: "phone" } },
    { ...valid, contact: { ...valid.contact, reply_method: "fax" } },
    { ...valid, items: [] },
    { ...valid, items: Array(101).fill(valid.items[0]) },
    { ...valid, items: [{ ...valid.items[0], quantity: 0 }] },
    { ...valid, items: [{ ...valid.items[0], quantity: 1.5 }] },
    { ...valid, items: [{ ...valid.items[0], quantity: 10001 }] },
    { ...valid, items: [{ ...valid.items[0], type: "gift" }] },
    { ...valid, items: [{ ...valid.items[0], description: "x".repeat(241) }] },
    { ...valid, items: [{ ...valid.items[0], notes: "x".repeat(2001) }] },
    { ...valid, contact: { ...valid.contact, name: "Visitor\u0007" } },
  ];
  for (const input of bad) expect(checkQuote(input)).toBeNull();
  expect(
    checkQuote({
      ...valid,
      contact: { ...valid.contact, reply_method: "phone", phone: "+1 555 0100" },
    }),
  ).not.toBeNull();
  expect(
    checkQuote({ ...valid, items: [{ ...valid.items[0], notes: "Line one\nLine two" }] }),
  ).not.toBeNull();
});

test("a saved request is acknowledged once and replays safely", async () => {
  const first = await post(valid);
  expect(first.status).toBe(202);
  expect(await first.json()).toEqual({ ok: true });
  expect((await post(valid)).status).toBe(202);
  expect((await post({ ...valid, items: [{ ...valid.items[0], quantity: 3 }] })).status).toBe(409);
  const db = new DatabaseSync(join(folder, site.id, "quotes.sqlite"));
  const rows = db.prepare("SELECT submission, request FROM quotes").all();
  db.close();
  expect(rows).toHaveLength(1);
  expect(JSON.parse(String(rows[0].request))).toEqual({
    contact: { name: "Visitor", email: "visitor@example.invalid", reply_method: "email" },
    items: [{ type: "product", description: "Placeholder product", quantity: 2 }],
  });
});

test("bad requests, robots and a missing store are refused", async () => {
  expect((await post(valid, "application/x-www-form-urlencoded")).status).toBe(415);
  expect((await post("{not json")).status).toBe(400);
  expect((await post({ ...valid, website: "spam" })).status).toBe(400);
  expect((await post({ ...valid, items: [] })).status).toBe(400);
  delete process.env.TISAN_ENQUIRY_DIR;
  expect((await post(valid)).status).toBe(503);
});

test("one sender is limited to ten requests in ten minutes", async () => {
  for (let n = 0; n < 10; n++) {
    const id = `3f1c2a4e-1b2c-4d3e-8f40-5a6b7c8d9e${String(n).padStart(2, "0")}`;
    expect((await post({ ...valid, submission: id })).status).toBe(202);
  }
  expect(
    (await post({ ...valid, submission: "3f1c2a4e-1b2c-4d3e-8f40-5a6b7c8d9eff" })).status,
  ).toBe(429);
});

test("states read as sent only after a saved acknowledgement", () => {
  expect(outcomeOf(202, true)).toBe("sent");
  expect(outcomeOf(202, false)).toBe("failed");
  expect(outcomeOf(503, false)).toBe("failed");
  expect(outcomeOf(0, false)).toBe("failed");
  expect(outcomeOf(429, false)).toBe("limited");
  expect(WORDS.sent.body("Placeholder Shop")).toBe(
    "Your quote request has been sent to Placeholder Shop.",
  );
  expect(WORDS.failed.body).toBe("Your details are still here. Try again.");
});
