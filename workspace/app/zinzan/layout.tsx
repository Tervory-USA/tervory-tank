import type { Metadata } from "next";
import "./zinzan.css";

export const metadata: Metadata = { title: "Zin.Zan · Tervory" };

export default function ZinzanLayout({ children }: { children: React.ReactNode }) {
  return children;
}
