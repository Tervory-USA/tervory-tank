import type { Metadata } from "next";
import Link from "next/link";
import { auth } from "@/lib/trigger-signin";
import { isFounder } from "@/lib/admin";
import { OpenDay, StartDay } from "./screens";
import "./street-law.css";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";
export const metadata: Metadata = { title: "Street Law · Zenas · Tervory" };

export default async function StreetLawPage() {
  let founder = false;
  try {
    founder = isFounder((await auth()).userId);
  } catch {
    founder = false;
  }
  return <main className="sl">
    <p className="sl-crumb"><Link href="/zenas">Zenas</Link> / Street Law</p>
    <h1>Street Law</h1>
    <p className="sl-lead">Free help with everyday civil questions in South Africa. Simple questions get the exact words of the law, with the source, after a reviewer checks them. Anything else goes to a volunteer.</p>
    <div className="sl-groups">
      {founder && <StartDay />}
      <OpenDay />
    </div>
  </main>;
}
