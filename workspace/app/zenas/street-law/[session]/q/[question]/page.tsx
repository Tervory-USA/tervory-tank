import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { QuestionView } from "../../../screens";
import { UUID } from "../../../street-law";
import "../../../street-law.css";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";
export const metadata: Metadata = { title: "Street Law question · Zenas · Tervory" };

export default async function StreetLawQuestion({ params }: { params: Promise<{ session: string; question: string }> }) {
  const { session, question } = await params;
  if (!UUID.test(session) || !UUID.test(question)) notFound();
  return <main className="sl">
    <p className="sl-crumb"><Link href="/zenas">Zenas</Link> / Street Law</p>
    <QuestionView session={session.toLowerCase()} question={question.toLowerCase()} />
  </main>;
}
