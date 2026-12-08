import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { auth } from "@/lib/trigger-signin";
import { isFounder } from "@/lib/admin";
import { DayView } from "../screens";
import { UUID } from "../street-law";
import "../street-law.css";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";
export const metadata: Metadata = { title: "Street Law day · Zenas · Tervory" };

export default async function StreetLawDay({ params }: { params: Promise<{ session: string }> }) {
  const { session } = await params;
  if (!UUID.test(session)) notFound();
  const { userId } = await auth();
  if (!userId) notFound();
  return <main className="sl">
    <p className="sl-crumb"><Link href="/zenas">Zenas</Link> / <Link href="/zenas/street-law">Street Law</Link> / Volunteer view</p>
    <DayView session={session.toLowerCase()} me={userId} founder={isFounder(userId)} />
  </main>;
}
