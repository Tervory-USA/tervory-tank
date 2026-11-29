"use client";
import {useEffect, useState} from "react";
import {radixJSON} from "./io";
import {FIRST_SCAN} from "./summary";
export type Receipt = {ledger_id: string; task_type: string; cost: number|null; would_have_cost: number|null};
const amount = (n: unknown) => n === null || typeof n === "number" && Number.isFinite(n) && n >= 0;
export function receiptRows(data: unknown): Receipt[] | null {
  const rows = (data as {items?: unknown})?.items;
  return Array.isArray(rows) && rows.every(r => r && typeof r.ledger_id === "string" && typeof r.task_type === "string"
    && amount(r.cost) && amount(r.would_have_cost)) ? rows : null;
}
const money = (n: number|null) => n === null ? "—" : n === 0 ? "$0.00" : "$" + n.toFixed(8);
export function ReceiptView({rows}: {rows: Receipt[]|null}) {
  return <section className="rx-card" aria-label="Receipts">
    <h2>Receipts</h2>
    <table style={{width:"100%", overflowWrap:"anywhere"}}><thead><tr><th scope="col">Radix</th><th scope="col">Cost</th><th scope="col">Would have cost</th></tr></thead>
      <tbody>{rows?.map(r => <tr key={r.ledger_id}><th scope="row">{r.task_type}</th><td>{money(r.cost)}</td><td>{money(r.would_have_cost)}</td></tr>)}</tbody>
    </table>
    {!rows?.length ? <><p>{rows === null ? "—" : "0"}</p><p>{FIRST_SCAN}</p></> : null}
  </section>;
}
export function RadixReceipts() {
  const [rows,setRows] = useState<Receipt[]|null>(null);
  useEffect(() => {
    let current: AbortController|undefined;
    const refresh = () => {
      current?.abort(); const controller = new AbortController(); current = controller;
      void radixJSON('/radix/receipts', {signal:controller.signal}).then(receiptRows)
        .then(value => {if (!controller.signal.aborted) setRows(value);})
        .catch(() => {if (!controller.signal.aborted) setRows(null);});
    };
    refresh(); window.addEventListener('radix:refresh',refresh);
    return () => {current?.abort();window.removeEventListener('radix:refresh',refresh);};
  },[]);
  return <ReceiptView rows={rows}/>;
}
