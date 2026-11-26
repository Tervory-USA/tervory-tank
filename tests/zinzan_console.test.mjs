// Zin.Zan console logic, one test per drawn state (Figma page 20, frame E, approved 25 Nov 2026).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { stripTypeScriptTypes } from "node:module";

const root = new URL("..", import.meta.url).pathname;
const source = readFileSync(join(root, "workspace/app/zinzan/model.ts"), "utf8");
const file = join(tmpdir(), `zinzan-model-${process.pid}.mjs`);
writeFileSync(file, stripTypeScriptTypes(source, { mode: "strip" }));
const model = await import(pathToFileURL(file).href);

// The shape of tank/ffl_transfers.py transfer_out (PR #882), fields the console reads.
const transfer = (overrides = {}) => ({
  id: "00000000-0000-4000-8000-000000000001", order_reference: "1001", status: "requested", channel: "email",
  created_at: "2026-11-20T15:04:00Z", reply_by: "2026-11-22T15:04:00Z",
  buyer: { name: "", state: "KS", email: "", phone: null },
  dealer: { name: "", licence_number: "", premises: null },
  check_state_law: false, state_check: { state: "KS", client_check: false }, licence_check: "matched", ...overrides,
});

test("transfer status: request sent, dealer accepted, dealer declined, no reply after the client's time", () => {
  assert.equal(model.statusLabel("requested", 48), "Request sent");
  assert.equal(model.statusLabel("accepted", 48), "Dealer accepted");
  assert.equal(model.statusLabel("declined", 48), "Dealer declined");
  assert.equal(model.statusLabel("no_reply", 48), "No reply after 48 hours");
  assert.equal(model.statusLabel("no_reply", 6), "No reply after 6 hours");
});

test("resend is offered only where it is drawn: declined and no reply, to a dealer with an email", () => {
  const statuses = ["requested", "accepted", "declined", "no_reply"];
  assert.deepEqual(statuses.filter(status => model.canResend(transfer({ status }))), ["declined", "no_reply"]);
  assert.deepEqual(statuses.filter(status => model.canResend(transfer({ status, channel: "call" }))), []);
});

test("no reply after the hours this request was given", () => {
  assert.equal(model.replyHours(transfer()), 48);
  assert.equal(model.replyHours(transfer({ reply_by: "2026-11-20T21:04:00Z" })), 6);
  assert.equal(model.replyHours(transfer({ reply_by: "not a date" })), 0);
  assert.equal(model.statusLabel("no_reply", model.replyHours(transfer())), "No reply after 48 hours");
});

test("licence check: matched our records, confirmed in FFL eZ Check, not on our records", () => {
  assert.equal(model.licenceState(transfer()), "matched");
  assert.equal(model.licenceState(transfer({ licence_check: "ezcheck_confirmed" })), "ezcheck");
  assert.equal(model.licenceState(transfer({ licence_check: "not_on_record" })), "not_found");
  assert.deepEqual(model.WORDS.licence, { matched: "Matched our records", ezcheck: "Confirmed in FFL eZ Check", not_found: "Not on our records" });
  assert.deepEqual(Object.values(model.LICENCE_ICON), ["/zinzan/licence-records.svg", "/zinzan/licence-ezcheck.svg", "/zinzan/licence-none.svg"]);
});

test("state law flag and section wording fill only the state", () => {
  assert.equal(model.stateLaw(transfer()), null);
  assert.equal(model.stateLaw(transfer({ check_state_law: true })), "KS");
  assert.equal(model.stateLaw(transfer({ check_state_law: true, state_check: null })), "");
  assert.equal(model.premisesLine({ street: "1 Main St", city: "Olathe", state: "KS", zip: "66061" }), "1 Main St, Olathe, KS 66061");
  assert.equal(model.premisesLine({ street: null, city: "Olathe", state: "KS" }), "Olathe, KS");
  assert.equal(model.premisesLine(null), "");
  assert.equal(model.WORDS.flag, "Check state law");
  assert.equal(model.WORDS.stateLawBody("Texas"),
    "This item needs state registration in Texas, or Texas's rule for it isn't on our records yet. Check the law before you ship.");
});

test("FFL eZ Check link and the order detail wording", () => {
  assert.equal(model.EZ_CHECK_URL, "https://fflezcheck.atf.gov");
  assert.equal(model.WORDS.openEzCheck, "Open FFL eZ Check");
  assert.equal(model.WORDS.checkedIt, "I checked it in FFL eZ Check");
  assert.equal(model.WORDS.ezPending, "Not yet confirmed in FFL eZ Check.");
  assert.equal(model.WORDS.matchedBody(model.formatDate("2026-11-20T15:00:00Z")), "The licence number matched our copy of ATF's FFL list on 20 Nov 2026.");
  assert.equal(model.WORDS.noReplyEvent(48), "No reply after 48 hours");
  assert.equal(model.WORDS.orderTitle("1001"), "Order 1001");
  assert.equal(model.WORDS.fflLine("1-23-456-78-9A-12345"), "FFL 1-23-456-78-9A-12345");
  assert.equal(model.formatDateTime("2026-11-20T15:04:00Z"), "20 Nov 2026, 15:04");
  assert.equal(model.formatDate("not a date"), "");
});

test("dealer no-reply time: the setting line and the hours a client may set", () => {
  assert.equal(model.WORDS.noReplySetting(48), "Dealer no-reply time: 48 hours");
  assert.equal(model.noReplyHours("72"), 72);
  assert.equal(model.noReplyHours(" 1 "), 1);
  assert.equal(model.noReplyHours(720), 720);
  for (const bad of ["0", "721", "1.5", "-3", "", "48h", null, undefined, "9999"]) assert.equal(model.noReplyHours(bad), null, String(bad));
});

test("Dot analytics starts at 0 and shows No data for the time from first tap to order", () => {
  assert.equal(model.formatCount(0), "0");
  assert.equal(model.formatCount(12345), "12,345");
  assert.equal(model.formatDuration(null), "No data");
  assert.equal(model.formatDuration(80_000), "1:20");
  assert.equal(model.formatDuration(5_000), "0:05");
  assert.deepEqual([...model.WORDS.metrics], ["Views", "Dots shown", "Taps", "Adds to cart", "Checkouts", "Orders", "First tap to order"]);
  assert.deepEqual([...model.COUNT_KEYS], ["views", "dots_shown", "taps", "adds_to_cart", "checkouts", "orders"]);
  assert.equal(model.grouping(undefined), "video");
  assert.equal(model.grouping("product"), "product");
  assert.equal(model.grouping(["product", "video"]), "video");
  assert.equal(model.grouping("buyer"), "video");
});

test("order ids are checked before any Tank path is built", () => {
  assert.equal(model.isTransferId("00000000-0000-4000-8000-000000000001"), true);
  for (const bad of ["../settings", "1001", "", null, "00000000-0000-4000-8000-000000000001/resend"]) assert.equal(model.isTransferId(bad), false);
});

test("every console word is on the page 20 wording table", () => {
  const table = new Set([
    "Orders", "Dot analytics", "Change", "Matched our records: the licence number is on our copy of ATF's FFL list.",
    "Confirmed in FFL eZ Check: you checked it in ATF's FFL eZ Check.", "Order", "Buyer", "Dealer", "Licence check", "Transfer", "Sent",
    "Matched our records", "Request sent", "Check state law", "Confirmed in FFL eZ Check", "Dealer accepted", "Dealer declined", "Resend",
    "Not on our records", "State law", "Not yet confirmed in FFL eZ Check.", "Open FFL eZ Check", "I checked it in FFL eZ Check",
    "Transfer request", "Resend request", "By video", "By product", "Views", "Dots shown", "Taps", "Adds to cart", "Checkouts",
    "First tap to order", "No data", "Video",
  ]);
  const words = [];
  const walk = value => {
    if (typeof value === "string") words.push(value);
    else if (Array.isArray(value)) value.forEach(walk);
    else if (value && typeof value === "object") Object.values(value).forEach(walk);
  };
  walk(model.WORDS);
  for (const word of words) assert.ok(table.has(word), word);
});
