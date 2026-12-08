import assert from "node:assert/strict";
import { test } from "node:test";
import { campaignStatus, detail, headline, id, newSeed, pageHref, percent, shown, type Campaign, type Measurement } from "./audit.ts";

const C = "11111111-1111-4111-8111-111111111111";
const A = "22222222-2222-4222-8222-222222222222";

const m = (over: Partial<Measurement> = {}): Measurement => ({ sample_size: 200, reviewed: 0, correct: 0, wrong: 0, unsure: 0,
  unreviewed: 200, accuracy: null, confidence_interval: null, ...over });
const campaign = (over: Partial<Campaign> = {}): Campaign => ({ id: C, name: "Texas", created_at: "2026-12-01T00:00:00Z",
  records: 300, finished: true, states: [{ state: "TX", status: "done", records: 300 }], audits: [], ...over });

test("only ids reach Tank paths", () => {
  assert.equal(id(C), C);
  assert.equal(id(C.toUpperCase()), C);
  assert.equal(id("../campaigns"), null);
  assert.equal(id(undefined), null);
  assert.equal(id([A, C]), A);
});

test("seeds are whole numbers Tank accepts", () => {
  assert.equal(newSeed(() => 0), 0);
  const seed = newSeed(() => 0.999999);
  assert.ok(Number.isSafeInteger(seed) && seed >= 0 && seed < 2 ** 63);
});

test("status says what the campaign can do next", () => {
  assert.equal(campaignStatus(campaign()), "Ready to audit");
  assert.equal(campaignStatus(campaign({ finished: false, states: [{ state: "TX", status: "done", records: 1 }, { state: "NV", status: "running", records: 1 }] })),
    "Running: 1 of 2 states finished");
  assert.equal(campaignStatus(campaign({ audits: [{ id: A, seed: 1, population_size: 250, created_at: "", created_by: "",
    reviewed_at: null, reviewed_by: null, measurement: m() }] })), "Audit drawn, not reviewed");
});

test("the headline quotes accuracy with its interval only after review", () => {
  assert.equal(headline(m()), "Not reviewed yet: 200 records to check.");
  assert.equal(headline(m({ reviewed: 200, correct: 180, wrong: 10, unsure: 10, unreviewed: 0, accuracy: 180 / 190,
    confidence_interval: { lower: 0.905, upper: 0.97 } })),
    "94.7% correct (95% interval 90.5% to 97.0%), from 190 decided records. 10 unsure, 0 not checked.");
  assert.equal(percent(null), "—");
});

test("unverified values are never shown as found", () => {
  assert.equal(shown({ value: "https://a.example", verified: false }), "—");
  assert.equal(shown({ value: "https://a.example", verified: true }), "https://a.example");
  assert.equal(shown(undefined), "—");
});

test("Tank's message is passed on only when it is plain text", () => {
  assert.equal(detail({ detail: "An audit requires at least 200 verified records in this campaign." }, "x"),
    "An audit requires at least 200 verified records in this campaign.");
  assert.equal(detail({ detail: "<b>no</b>" }, "fallback"), "fallback");
  assert.equal(detail({ detail: [{ msg: "x" }] }, "fallback"), "fallback");
  assert.equal(detail(null, "fallback"), "fallback");
});

test("page links carry only known keys", () => {
  assert.equal(pageHref({}), "/base/audit");
  assert.equal(pageHref({ campaign: C, audit: A }), `/base/audit?campaign=${C}&audit=${A}`);
  assert.ok(pageHref({ error: "x".repeat(400) }).length < 330);
});
