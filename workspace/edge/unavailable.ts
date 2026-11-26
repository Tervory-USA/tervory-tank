// Approved Figma states (page "15 · Proposed states", 24 Nov): Workspace home,
// founder control and Unpriced while Tank is unavailable. The last data this
// user saw is shown greyed under its own labels; nothing here is sample data.
// Shared by the Worker (full document) and the pages' own edge fallback.
import { coldStartMessage, unpricedColdStartMessage } from "./contracts";

export type HomeSeen = { screen: "/"; jobsDone: string; saved: string; recent: { title: string; status: string }[] };
export type ControlMetric = { label: string; value: string; note: string; points: string | null };
export type ControlSeen = { screen: "/control"; metrics: ControlMetric[]; needs: { total: number; items: { text: string; actions: string[] }[] } };
export type UnpricedSeen = { screen: "/admin/unpriced"; last: { when: string; account: string; work: string; provider: string; cost: string; receipt: string } | null };
export type LastSeen = HomeSeen | ControlSeen | UnpricedSeen;
export type UnavailableScreen = LastSeen["screen"];

export const lastSeenId = "workspace-last-seen";

/** JSON for a script element: no closing tag or comment can escape it. */
export function lastSeenJson(data: LastSeen) {
  return JSON.stringify(data).replace(/</g, "\\u003c").replace(/>/g, "\\u003e").replace(/&/g, "\\u0026")
    .replace(/\u2028/g, "\\u2028").replace(/\u2029/g, "\\u2029");
}

const text = (value: unknown) => typeof value === "string" ? value : "";
const list = (value: unknown) => Array.isArray(value) ? value : [];

/** Reads the last-seen block from a stored page body for the same screen only. */
export function readLastSeen(html: string, screen: UnavailableScreen): LastSeen | null {
  const found = new RegExp(`<script type="application/json" id="${lastSeenId}"[^>]*>([^<]*)</script>`).exec(html);
  if (!found) return null;
  let value: Record<string, unknown>;
  try { value = JSON.parse(found[1]); } catch { return null; }
  if (!value || typeof value !== "object" || value.screen !== screen) return null;
  if (screen === "/") return { screen, jobsDone: text(value.jobsDone), saved: text(value.saved),
    recent: list(value.recent).map(row => ({ title: text(row?.title), status: text(row?.status) })) };
  if (screen === "/control") {
    const needs = (value.needs ?? {}) as Record<string, unknown>;
    return { screen, metrics: list(value.metrics).map(row => ({ label: text(row?.label), value: text(row?.value), note: text(row?.note),
      points: typeof row?.points === "string" && /^[\d.,\s-]+$/.test(row.points) ? row.points : null })),
      needs: { total: Number.isSafeInteger(needs.total) ? needs.total as number : 0,
        items: list(needs.items).map(row => ({ text: text(row?.text), actions: list(row?.actions).map(text) })) } };
  }
  const last = value.last as Record<string, unknown> | null;
  return { screen, last: last && typeof last === "object" ? { when: text(last.when), account: text(last.account), work: text(last.work),
    provider: text(last.provider), cost: text(last.cost), receipt: text(last.receipt) } : null };
}

const escape = (value: string) => value.replace(/[&<>"']/g, character => `&#${character.charCodeAt(0)};`);
const icon = (name: string, size: number, extra = "") => `<img src="/edge-states/${name}.svg" width="${size}" height="${size}" alt=""${extra}>`;

export const unavailableCss = `
@font-face{font-family:"Inter edge";src:url(/edge-states/inter.woff2) format("woff2");font-weight:100 900;font-display:swap}
.eu{--eu-text:#001840;--eu-muted:#3d4a66;--eu-border:#b8bfd0;--eu-canvas:#f4f6fa;min-height:100vh;box-sizing:border-box;background:var(--eu-canvas);color:var(--eu-text);font-family:"Inter edge",Inter,Arial,sans-serif;line-height:normal;padding-bottom:40px}
.eu *{box-sizing:border-box;margin:0}
.eu-header{height:68px;background:#fff;border-bottom:1px solid var(--eu-border);padding:21px 40px 0}
.eu-header img{display:block;width:144px;height:26.4px;object-fit:contain}
.eu-main{padding:40px 32px 0}
.eu-status{display:flex;align-items:center;gap:16px;padding:16px;background:#fff;border:1px solid var(--eu-border);border-radius:12px;overflow:hidden}
.eu-status img{flex:none}
.eu-status p{font-size:20px;font-weight:500;color:var(--eu-text)}
.eu-cached{opacity:.52;color:var(--eu-muted);margin-top:54px}
.eu-card{background:#fff;border:1px solid var(--eu-border);overflow:hidden}
.eu-kpis{display:flex;gap:16px;align-items:flex-start}
.eu-kpis .eu-card{flex:1 0 0;min-width:1px;display:flex;flex-direction:column;gap:6px;padding:22px;border-radius:16px;white-space:nowrap}
.eu-kpis .eu-label{font-size:14px}
.eu-kpis .eu-value{font-size:40px;font-weight:600}
.eu-recent{margin-top:34px;display:flex;flex-direction:column;gap:10px;padding:22px;border-radius:16px}
.eu-recent h2{font-size:17px;font-weight:400}
.eu-job{display:flex;align-items:center;gap:10px;padding:6px 0}
.eu-job .eu-title{flex:1 0 0;min-width:1px;font-size:15px}
.eu-job img{flex:none}
.eu-job .eu-state{font-size:14px;white-space:nowrap}
.eu-metrics{display:flex;gap:14px;align-items:flex-start}
.eu-metric{flex:1 0 0;min-width:1px;display:flex;flex-direction:column;gap:6px;padding:20px;border-radius:14px;white-space:nowrap}
.eu-metric .eu-label{font-size:13px}
.eu-metric .eu-value{font-size:26px;font-weight:600}
.eu-sub{display:flex;align-items:center;gap:8px}
.eu-sub p{font-size:12px}
.eu-sub span{flex:1 0 0;height:1px;min-width:1px}
.eu-sub svg{flex:none;display:block}
.eu-needs{margin-top:27px;display:flex;flex-direction:column;gap:12px;padding:20px;border-radius:14px}
.eu-needs-head{display:flex;align-items:flex-start;white-space:nowrap}
.eu-needs-head h2{font-size:16px;font-weight:400}
.eu-needs-head span{flex:1 0 0}
.eu-needs-head p{font-size:14px;font-weight:600}
.eu-item{display:flex;align-items:center;gap:8px;padding:6px 0}
.eu-item p{flex:1 0 0;min-width:1px;font-size:13px}
.eu-action{flex:none;font-size:13px;padding:7px 12px;border-radius:8px;background:var(--eu-border);white-space:nowrap}
.eu-action.eu-secondary{background:#fff;border:1px solid var(--eu-border);padding:6px 11px}
.eu-fields{margin-top:54px;opacity:.5;position:relative;display:grid;grid-template-columns:repeat(6,minmax(0,1fr));column-gap:48px;padding:20px 22px 40px;border-radius:12px;color:var(--eu-text)}
.eu-fields::before{content:"";position:absolute;left:0;right:0;top:88px;height:1px;background:var(--eu-border)}
.eu-field{display:grid;grid-template-rows:20px 53px 24px;row-gap:10px;min-width:0}
.eu-field h2{font-size:16px;font-weight:600}
.eu-field p{font-size:16px;min-height:24px;overflow-wrap:anywhere}
@media (max-width:760px){
.eu-header{padding:21px 16px 0}
.eu-main{padding:24px 16px 0}
.eu-status p{font-size:17px}
.eu-cached{margin-top:43px}
.eu-fields{margin-top:43px}
.eu-kpis{flex-direction:column}
.eu-kpis .eu-card{flex:none;width:calc(100% - 16px);gap:8px;white-space:normal}
.eu-kpis .eu-value{font-size:32px}
.eu-recent{margin-top:24px;width:calc(100% - 16px)}
.eu-job{flex-direction:column;align-items:center;min-height:77px}
.eu-job .eu-title,.eu-job .eu-state{flex:none;width:100%}
.eu-metrics{flex-direction:column}
.eu-metric{flex:none;width:calc(100% - 32px);gap:8px;white-space:normal}
.eu-sub{flex-direction:column;align-items:center}
.eu-sub p{width:100%}
.eu-sub span{display:none}
.eu-needs{margin-top:24px;width:calc(100% - 32px)}
.eu-needs-head{flex-direction:column;gap:8px}
.eu-needs-head span{display:none}
.eu-item{flex-direction:column;align-items:stretch}
.eu-item p{flex:none}
.eu-action,.eu-action.eu-secondary{padding:12px;background:var(--eu-border)}
.eu-action.eu-secondary{padding:11px}
.eu-fields{display:block;padding:0 16px}
.eu-fields::before{display:none}
.eu-field{display:grid;grid-template-columns:20px 100px minmax(0,1fr);grid-template-rows:none;column-gap:16px;align-items:start;height:56px;padding-top:10px;border-bottom:1px solid var(--eu-border)}
.eu-field:last-child{border-bottom:0;height:auto;padding-bottom:24px}
.eu-field img{margin-top:6px}
.eu-field p{margin-left:-3px}
}`;

function home(data: HomeSeen) {
  return `<div class="eu-cached"><div class="eu-kpis">
<section class="eu-card"><p class="eu-label">Jobs done this month</p><p class="eu-value">${escape(data.jobsDone)}</p></section>
<section class="eu-card"><p class="eu-label">You saved</p><p class="eu-value">${escape(data.saved)}</p></section></div>
<section class="eu-card eu-recent"><h2>Recent work</h2>${data.recent.map(job => `<div class="eu-job"><p class="eu-title">${escape(job.title)}</p>${icon("status-dot", 10)}<p class="eu-state">${escape(job.status)}</p></div>`).join("")}</section></div>`;
}

function control(data: ControlSeen) {
  const spark = (points: string | null) => `<svg width="120" height="32" viewBox="0 0 120 32" aria-hidden="true">${points ? `<polyline points="${escape(points)}" fill="none" stroke="#001840" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>` : ""}</svg>`;
  return `<div class="eu-cached"><div class="eu-metrics">${data.metrics.map(metric => `<section class="eu-card eu-metric"><p class="eu-label">${escape(metric.label)}</p><p class="eu-value">${escape(metric.value)}</p><div class="eu-sub">${metric.note ? `<p>${escape(metric.note)}</p>` : ""}<span></span>${spark(metric.points)}</div></section>`).join("")}</div>
<section class="eu-card eu-needs"><div class="eu-needs-head"><h2>Needs you</h2><span></span>${data.needs.total > 0 ? `<p>${data.needs.total}</p>` : ""}</div>${data.needs.items.map(item => `<div class="eu-item"><p>${escape(item.text)}</p>${item.actions.map(action => `<span class="eu-action${action === "Later" ? " eu-secondary" : ""}">${escape(action)}</span>`).join("")}</div>`).join("")}</section></div>`;
}

const unpricedFields = [["When", "clock-3", "when"], ["Account", "monitor", "account"], ["Work", "layers-3", "work"],
  ["Provider", "hard-drive", "provider"], ["Cost", "credit-card", "cost"], ["Receipt", "receipt", "receipt"]] as const;

function unpriced(data: UnpricedSeen | null) {
  return `<section class="eu-card eu-fields">${unpricedFields.map(([label, name, key]) => `<div class="eu-field">${icon(name, 20)}<h2>${label}</h2><p>${escape(data?.last?.[key] ?? "")}</p></div>`).join("")}</section>`;
}

/** The approved state's body markup. `data` is only ever this user's own last view. */
export function unavailableMarkup(screen: UnavailableScreen, data: LastSeen | null) {
  const message = screen === "/admin/unpriced" ? unpricedColdStartMessage : coldStartMessage;
  const cached = screen === "/admin/unpriced" ? unpriced(data?.screen === screen ? data : null)
    : data?.screen === "/" ? home(data) : data?.screen === "/control" ? control(data) : "";
  return `<div class="eu"><header class="eu-header"><img src="/brand/tervory-logo-on-white.png" alt="Tervory AI" width="144" height="26"></header>
<main class="eu-main"><div class="eu-status" role="status">${icon("cloud-off", 24)}<p>${message}</p></div>${cached}</main></div>`;
}

export function unavailableDocument(screen: UnavailableScreen, data: LastSeen | null) {
  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Tervory</title><style>body{margin:0}${unavailableCss}</style></head><body>${unavailableMarkup(screen, data)}</body></html>`;
}
