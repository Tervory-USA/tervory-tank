"use client";

import { OrganisationSwitcher, SignoutButton, useSignin } from "@/app/trigger-signin-provider";
import Link from "next/link";
import { usePathname, useSearchParams, useSelectedLayoutSegments } from "next/navigation";
import { Suspense, useEffect, useRef, useState } from "react";
import {
  FOUNDER_LINKS,
  REST_LINKS,
  REVIEW_LINK,
  TOP_LINKS,
  linkIsCurrent,
  logoWidth,
  pageMeta,
  pageSection,
  usesOwnShell,
  type NavLink,
} from "./product-nav";
import { InAppShell, SquadFounderProvider, SquadLinks } from "./squad-links";

export type ShellAccess = { founder: boolean; reviewer: boolean; admin?: boolean };

export function Shell({
  founder: initialFounder,
  reviewer: initialReviewer,
  admin: initialAdmin = false,
  readAccess,
  children,
}: {
  founder: boolean;
  reviewer: boolean;
  admin?: boolean;
  readAccess: () => Promise<ShellAccess>;
  children: React.ReactNode;
}) {
  const browserPathname = usePathname() ?? "";
  const [routeRoot] = useSelectedLayoutSegments();
  // Product hosts rewrite / to a room without changing the browser pathname.
  const pathname = browserPathname === "/" && routeRoot ? `/${routeRoot}` : browserPathname;
  const { isLoaded, isSignedIn, userId } = useSignin();
  const [founder, setFounder] = useState(initialFounder);
  const [reviewer, setReviewer] = useState(initialReviewer);
  const [admin, setAdmin] = useState(initialAdmin);
  const [menu, setMenu] = useState(false);

  useEffect(() => {
    if (!isLoaded) return;
    let live = true;
    readAccess()
      .then((value) => {
        if (!live) return;
        setFounder(value.founder);
        setReviewer(value.reviewer);
        setAdmin(value.admin === true);
      })
      .catch(() => {
        if (!live) return;
        setFounder(false);
        setReviewer(false);
        setAdmin(false);
      });
    return () => {
      live = false;
    };
  }, [isLoaded, userId, readAccess]);

  useEffect(() => {
    setMenu(false);
  }, [pathname]);

  const menuButton = useRef<HTMLButtonElement>(null);
  const closeMenu = () => {
    setMenu(false);
    menuButton.current?.focus();
  };

  useEffect(() => {
    if (!menu) return;
    const media = window.matchMedia("(min-width: 801px)");
    const resize = () => { if (media.matches) setMenu(false); };
    document.getElementById("shell-side-close")?.focus();
    const escape = (event: KeyboardEvent) => {
      // Squad's portal handles its own Escape and focus return first.
      if (event.defaultPrevented || event.key !== "Escape" || document.querySelector(".squad-pop:not([hidden])")) return;
      event.preventDefault();
      setMenu(false);
      menuButton.current?.focus();
    };
    document.addEventListener("keydown", escape);
    media.addEventListener("change", resize);
    return () => {
      document.removeEventListener("keydown", escape);
      media.removeEventListener("change", resize);
    };
  }, [menu]);

  if (usesOwnShell(pathname)) return (
    <SquadFounderProvider founder={founder}>
      <a className="shell-skip" href="#shell-content">Skip to content</a><main id="shell-content" tabIndex={-1}>{children}</main>
    </SquadFounderProvider>
  );

  const meta = pageMeta(pathname, founder, reviewer);

  return (
    <SquadFounderProvider founder={founder}>
      <InAppShell.Provider value={true}>
        <div className={menu ? "app-shell product menu-open" : "app-shell product"}>
          <a className="shell-skip" href="#shell-content">Skip to content</a>
          <header className="shell-mobile">
            <img src="/brand/tervory-logo.png" alt="Tervory" width={164} height={30} />
            <button type="button" className="shell-menu" id="shell-menu" ref={menuButton} aria-expanded={menu} aria-controls="app-sidebar" onClick={() => setMenu((open) => !open)}>Menu</button>
          </header>
          {menu ? (
            <button type="button" className="shell-dim" aria-label="Close menu" onClick={closeMenu} />
          ) : null}
          <Suspense fallback={<ShellBar pathname={pathname} search="" hash="" founder={founder} reviewer={reviewer} admin={admin} menu={menu} onClose={closeMenu} />}>
            <ShellBarLive pathname={pathname} founder={founder} reviewer={reviewer} admin={admin} menu={menu} onClose={closeMenu} />
          </Suspense>
          <div className="shell-main">
            <header className="shell-topbar" aria-label="Page header">
              <div className="shell-topbar-id">
                {meta.product ? (
                  <>
                    <span className="shell-product-badge">
                      <img
                        src={meta.product.logo}
                        alt={meta.product.label}
                        width={logoWidth(meta.product, 18)}
                        height={18}
                      />
                    </span>
                    {meta.subtitle ? <span className="shell-topbar-sub">{meta.subtitle}</span> : null}
                  </>
                ) : (
                  <>
                    <span className="shell-topbar-title">{meta.title}</span>
                    {meta.subtitle ? <span className="shell-topbar-sub">{meta.subtitle}</span> : null}
                  </>
                )}
              </div>
              {isSignedIn ? (
                <div className="shell-topbar-account">
                  <OrganisationSwitcher />
                  <SignoutButton />
                </div>
              ) : null}
            </header>
            <main id="shell-content" className="shell-body" tabIndex={-1}>{children}</main>
          </div>
        </div>
      </InAppShell.Provider>
    </SquadFounderProvider>
  );
}

function ShellBarLive({
  pathname,
  founder,
  reviewer,
  admin,
  menu,
  onClose,
}: {
  founder: boolean;
  reviewer: boolean;
  admin: boolean;
  menu: boolean;
  onClose: () => void;
  pathname: string;
}) {
  const search = useSearchParams();
  const [hash, setHash] = useState("");

  useEffect(() => {
    const read = () => setHash(window.location.hash);
    read();
    window.addEventListener("hashchange", read);
    return () => window.removeEventListener("hashchange", read);
  }, [pathname]);

  return (
    <ShellBar
      pathname={pathname}
      search={search.toString()}
      hash={hash}
      founder={founder}
      reviewer={reviewer}
      admin={admin}
      menu={menu}
      onClose={onClose}
    />
  );
}

function ShellBar({
  pathname,
  search,
  hash,
  founder,
  reviewer,
  admin,
  menu,
  onClose,
}: {
  pathname: string;
  search: string;
  hash: string;
  founder: boolean;
  reviewer: boolean;
  admin: boolean;
  menu: boolean;
  onClose: () => void;
}) {
  const section = pageSection(pathname, founder, reviewer, admin);
  const current = (href: string) => linkIsCurrent(href, pathname, search, hash);
  // SigninDirectory 7 (Core 3) removed <SignedIn>; check the session with useAuth instead.
  const { isSignedIn } = useSignin();

  return (
    <aside id="app-sidebar" className={menu ? "shell-side open" : "shell-side"} aria-label="Sidebar">
      <div className="shell-brand">
        <img src="/brand/tervory-logo.png" alt="Tervory" width={164} height={30} />
        <button type="button" className="shell-side-close" id="shell-side-close" onClick={onClose}>Close</button>
      </div>
      {isSignedIn ? (
        <div className="shell-account">
          <OrganisationSwitcher />
          <SignoutButton />
        </div>
      ) : null}
      <p className="shell-kicker">Workspace</p>
      <nav className="shell-nav" aria-label="Workspace">
        {TOP_LINKS.map((link) => (
          <ShellLink key={link.label} link={link} current={current(link.href)} onClose={onClose} />
        ))}
      </nav>
      <p className="shell-kicker">Products</p>
      <SquadLinks active founder={founder} />
      {section ? (
        <nav className="shell-nav shell-own" aria-label={section.title}>
          <p className="shell-kicker">{section.title}</p>
          {section.links.map((link) => (
            <ShellLink key={link.href + link.label} link={link} current={current(link.href)} onClose={onClose} />
          ))}
        </nav>
      ) : null}
      <div className="shell-spacer" />
      <p className="shell-kicker">Account</p>
      <nav className="shell-nav" aria-label="Account">
        {REST_LINKS.map((link) => (
          <ShellLink key={link.label} link={link} current={current(link.href)} onClose={onClose} />
        ))}
      </nav>
      {reviewer || founder ? (
        <>
          <p className="shell-kicker">Operations</p>
          <nav className="shell-nav" aria-label="Operations">
            {reviewer ? <ShellLink link={REVIEW_LINK} current={current(REVIEW_LINK.href)} onClose={onClose} /> : null}
            {founder ? FOUNDER_LINKS.map((link) => (
              <ShellLink key={link.href} link={link} current={current(link.href)} onClose={onClose} />
            )) : null}
          </nav>
        </>
      ) : null}
    </aside>
  );
}

function NavIcon({ label }: { label: string }) {
  const props = {
    className: "shell-icon",
    width: 16,
    height: 16,
    viewBox: "0 0 16 16",
    fill: "none",
    stroke: "currentColor",
    strokeWidth: 1.5,
    strokeLinecap: "round" as const,
    strokeLinejoin: "round" as const,
    "aria-hidden": true,
  };
  switch (label) {
    case "Dashboard":
      return <svg {...props}><rect x="2" y="2" width="5" height="5" rx="1" /><rect x="9" y="2" width="5" height="5" rx="1" /><rect x="2" y="9" width="5" height="5" rx="1" /><rect x="9" y="9" width="5" height="5" rx="1" /></svg>;
    case "Projects":
      return <svg {...props}><path d="M2.25 4.25a1 1 0 0 1 1-1h3l1.3 1.5h5.2a1 1 0 0 1 1 1v6.25a1 1 0 0 1-1 1h-9.5a1 1 0 0 1-1-1v-7.75Z" /></svg>;
    case "Chats":
      return <svg {...props}><path d="M2.5 3.5h11a1 1 0 0 1 1 1v6.5a1 1 0 0 1-1 1H6.5L3 14v-2h-.5a1 1 0 0 1-1-1V4.5a1 1 0 0 1 1-1Z" /></svg>;
    case "Ledger":
      return <svg {...props}><path d="M4 2.5h8a1 1 0 0 1 1 1v10l-2-1.2-2 1.2-2-1.2-2 1.2-2-1.2v-10a1 1 0 0 1 1-1Z" /><path d="M5.5 6h5M5.5 8.5h3.5" /></svg>;
    case "Billing":
      return <svg {...props}><rect x="2" y="3.5" width="12" height="9" rx="1.5" /><path d="M2 6.5h12M5 9.5h2.5" /></svg>;
    case "Tasks":
      return <svg {...props}><path d="M3 4.5 4.5 6 7 3.5M9 5h4M3 9.5 4.5 11 7 8.5M9 10h4" /></svg>;
    case "Data":
      return <svg {...props}><ellipse cx="8" cy="4" rx="5" ry="1.8" /><path d="M3 4v4c0 1 2.2 1.8 5 1.8s5-.8 5-1.8V4M3 8v4c0 1 2.2 1.8 5 1.8s5-.8 5-1.8V8" /></svg>;
    case "Prices":
      return <svg {...props}><path d="M2.5 11.5 6 8l2.5 2.2 5-5.7" /><path d="M10.5 4.5h3v3" /></svg>;
    case "Settings":
      return <svg {...props}><circle cx="8" cy="8" r="2.2" /><path d="M8 2.2v1.3M8 12.5v1.3M2.2 8h1.3M12.5 8h1.3M3.9 3.9l.9.9M11.2 11.2l.9.9M12.1 3.9l-.9.9M4.8 11.2l-.9.9" /></svg>;
    case "CLI sign-ins":
      return <svg {...props}><rect x="2" y="3" width="12" height="10" rx="1.5" /><path d="m4.5 6.5 2 1.7-2 1.7M8 10h3" /></svg>;
    case "Support":
      return <svg {...props}><circle cx="8" cy="8" r="5.5" /><path d="M6.4 6.3a1.7 1.7 0 0 1 3.2.7c0 1.1-1.6 1.3-1.6 2.3M8 11.4v.2" /></svg>;
    case "Control":
      return <svg {...props}><path d="M3 4.5h10M3 8h10M3 11.5h10" /><circle cx="6" cy="4.5" r="1.3" fill="currentColor" /><circle cx="10.5" cy="8" r="1.3" fill="currentColor" /><circle cx="7.5" cy="11.5" r="1.3" fill="currentColor" /></svg>;
    case "Review":
      return <svg {...props}><path d="M3.5 3h9a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1h-9a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1Z" /><path d="m5.5 8 1.6 1.6L10.8 6" /></svg>;
    default:
      return <svg {...props}><circle cx="8" cy="8" r="2.2" /></svg>;
  }
}

function ShellLink({ link, current, onClose }: { link: NavLink; current: boolean; onClose: () => void }) {
  const external = link.href.startsWith("http") && !link.href.startsWith("https://app.tervory.com/");
  if (external) {
    return (
      <a href={link.href} target="_blank" rel="noreferrer">
        <NavIcon label={link.label} />
        {link.label}
        <span className="shell-sr"> (opens a new tab)</span>
      </a>
    );
  }
  return (
    <Link href={link.href} aria-current={current ? "page" : undefined} onClick={onClose}>
      <NavIcon label={link.label} />
      {link.label}
    </Link>
  );
}
