import { site } from "@/lib/site";
import { WORDS } from "./fields";
import { QuoteForm } from "./form";

export const dynamic = "force-dynamic";
export const metadata = { title: WORDS.title };

export default function QuotePage() {
  // The scaffold writes the site's name and pages into lib/site.ts; the bare template has neither.
  const { name, pages } = site as { name?: unknown; pages?: { href: string }[] };
  return (
    <QuoteForm
      shop={typeof name === "string" ? name : ""}
      privacy={Array.isArray(pages) && pages.some((page) => page.href === "/privacy")}
    />
  );
}
