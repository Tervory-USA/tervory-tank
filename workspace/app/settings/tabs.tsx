import Link from "next/link";

// The tenant-admin settings pages link to each other; the main menu is the redesign's.
const TABS = [
  ["/settings/profile", "Business profile"],
  ["/settings/paid-steps", "Paid steps"],
  ["/settings/developers", "Developer keys"],
  ["/settings/vouch", "Agent purchases"],
] as const;

export function SettingsTabs({ current }: { current: string }) {
  return <nav className="admin-tabs" aria-label="Settings">
    {TABS.map(([href, label]) => <Link key={href} href={href} aria-current={href === current ? "page" : undefined}>{label}</Link>)}
  </nav>;
}
