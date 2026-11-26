import { readFileSync } from "node:fs";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";

import { OUTCOMES, outcomeOf, sendLabel } from "../app/contact/delivery";
import ContactPage from "../app/contact/page";

// Figma page 17 (755:23687), wording approved 24 Nov 2026.
test("sent uses the approved wording and needs a saved acknowledgement", () => {
  expect(OUTCOMES.sent).toEqual({
    heading: "Your message is sent",
    body: "Thank you. We'll reply as soon as we can.",
  });
  expect(outcomeOf(202, true)).toEqual({ outcome: "sent", retry: false });
  // A 2xx without {ok:true} from the route never reads as sent.
  expect(outcomeOf(202, false).outcome).toBe("failed");
  expect(outcomeOf(200, false).outcome).toBe("failed");
});

test("save failed uses the approved wording and a Try again button", () => {
  expect(OUTCOMES.failed).toEqual({
    heading: "Your message wasn't sent",
    body: "Please try again.",
  });
  expect(sendLabel("failed")).toBe("Try again");
  expect(outcomeOf(503, false)).toEqual({ outcome: "failed", retry: true });
  expect(outcomeOf(0, false)).toEqual({ outcome: "failed", retry: true });
  for (const status of [400, 409, 415]) {
    expect(outcomeOf(status, false)).toEqual({ outcome: "failed", retry: false });
  }
});

test("rate limited uses the approved wording and keeps Send", () => {
  expect(OUTCOMES.limited).toEqual({
    heading: "Please wait a moment",
    body: "Too many messages were sent from here. Try again in a few minutes.",
  });
  expect(outcomeOf(429, false)).toEqual({ outcome: "limited", retry: false });
  expect(sendLabel("limited")).toBe("Send");
});

test("before sending, the page shows only the form and its existing words", () => {
  expect(sendLabel("idle")).toBe("Send");
  const html = renderToStaticMarkup(createElement(ContactPage));
  expect(html).toContain(">Contact</h1>");
  expect(html).toContain('data-outcome="idle"');
  expect(html).toContain(">Send</button>");
  for (const { heading, body } of Object.values(OUTCOMES)) {
    expect(html).not.toContain(heading.replaceAll("'", "&#x27;"));
    expect(html).not.toContain(body.replaceAll("'", "&#x27;"));
  }
});

test("no other words are drawn for the contact states", () => {
  const source = readFileSync("app/contact/delivery.tsx", "utf8");
  const strings = [...source.matchAll(/"([A-Z][^"]*[a-z.][^"]*)"/g)].map((m) => m[1]);
  const approved = new Set([
    "Contact",
    "Send",
    "Try again",
    ...Object.values(OUTCOMES).flatMap(({ heading, body }) => [heading, body]),
  ]);
  for (const text of strings) expect(approved, text).toContain(text);
});
