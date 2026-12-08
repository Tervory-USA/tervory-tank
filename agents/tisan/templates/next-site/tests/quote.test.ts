import { beforeEach, expect, test } from "vitest";

import { POST } from "../app/api/quote/route";
import { handle } from "../lib/quote-store";
import { checkQuote, outcomeOf, WORDS } from "../app/quote/fields";
import { localD1 } from "./d1";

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
let db = localD1();

beforeEach(() => {
  db = localD1();
});

const request = (body: unknown, type = "application/json", peer = "192.0.2.1") =>
  new Request("http://site.invalid/api/quote", {
    method: "POST",
    headers: { "content-type": type, "cf-connecting-ip": peer },
    body: typeof body === "string" ? body : JSON.stringify(body),
  });
const post = (body: unknown, type = "application/json", peer = "192.0.2.1") =>
  handle(request(body, type, peer), db);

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
  const rows = db.raw.prepare("SELECT submission, request FROM quotes").all();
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
  expect((await handle(request(valid), null)).status).toBe(503);
  // Outside Cloudflare (no SITE_DB binding) the route refuses rather than losing a request.
  expect((await POST(request(valid))).status).toBe(503);
});

test("one sender is limited to ten requests in ten minutes", async () => {
  for (let n = 0; n < 10; n++) {
    const id = `3f1c2a4e-1b2c-4d3e-8f40-5a6b7c8d9e${String(n).padStart(2, "0")}`;
    expect((await post({ ...valid, submission: id })).status).toBe(202);
  }
  expect(
    (await post({ ...valid, submission: "3f1c2a4e-1b2c-4d3e-8f40-5a6b7c8d9eff" })).status,
  ).toBe(429);
  // Another sender is still served; a replay of a saved request is never limited.
  expect(
    (
      await post(
        { ...valid, submission: "3f1c2a4e-1b2c-4d3e-8f40-5a6b7c8d9efe" },
        undefined,
        "192.0.2.2",
      )
    ).status,
  ).toBe(202);
  expect(
    (await post({ ...valid, submission: "3f1c2a4e-1b2c-4d3e-8f40-5a6b7c8d9e00" })).status,
  ).toBe(202);
});

test("the whole site is limited to a hundred requests in ten minutes", async () => {
  for (let n = 0; n < 100; n++) {
    const id = `3f1c2a4e-1b2c-4d3e-8f40-${String(n).padStart(12, "0")}`;
    expect((await post({ ...valid, submission: id }, undefined, `198.51.100.${n}`)).status).toBe(
      202,
    );
  }
  const late = { ...valid, submission: "3f1c2a4e-1b2c-4d3e-8f40-ffffffffffff" };
  expect((await post(late, undefined, "203.0.113.9")).status).toBe(429);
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
