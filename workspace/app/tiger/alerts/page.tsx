import type { Metadata } from "next";
import "../../record-pages.css";
import { AlertHistory } from "../alert-history";
import { loadTiger } from "../load";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Alert history · Tiger · Tervory" };

/** Every alert kind Tiger sends, for the signed-in tenant only (loadTiger reads with that tenant's id). */
export default async function TigerAlertHistoryPage() {
  const { data } = await loadTiger();
  return <AlertHistory rows={data.alerts} />;
}
