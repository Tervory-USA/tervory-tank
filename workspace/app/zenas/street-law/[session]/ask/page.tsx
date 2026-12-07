import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { AskForm } from "../../screens";
import { UUID } from "../../street-law";
import "../../street-law.css";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";
export const metadata: Metadata = { title: "Ask Street Law · Zenas · Tervory" };

export default async function StreetLawAsk({ params }: { params: Promise<{ session: string }> }) {
  const { session } = await params;
  if (!UUID.test(session)) notFound();
  return <main className="sl">
    <p className="sl-crumb"><Link href="/zenas">Zenas</Link> / Street Law</p>
    <h1>Street Law</h1>
    <AskForm session={session.toLowerCase()} />
  </main>;
}
