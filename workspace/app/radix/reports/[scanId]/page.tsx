import type { Metadata } from "next";
import { notFound } from "next/navigation";
import "../../../record-pages.css";
import { loadReport } from "../../records";
import { RadixReportView } from "../../records-view";

export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: "Private report · Radix · Tervory" };

export default async function RadixReportPage({ params }: { params: Promise<{ scanId: string }> }) {
  const report = await loadReport((await params).scanId);
  if (!report) notFound();
  return <RadixReportView report={report} />;
}
