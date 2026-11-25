import type { Metadata } from "next";
import "../../record-pages.css";
import { loadRecords } from "../records";
import { RadixRecords } from "../records-view";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Findings and Reports · Radix · Tervory" };

export default async function RadixRecordsPage() {
  return <RadixRecords rows={await loadRecords()} />;
}
