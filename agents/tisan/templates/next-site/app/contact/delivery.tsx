"use client";

import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import site from "../../lib/enquiry-site.json";

export type Outcome = "idle" | "sent" | "failed" | "limited";

/** Founder-approved wording (24 Nov 2026), drawn on Figma page 17. */
export const OUTCOMES: Record<Exclude<Outcome, "idle">, { heading: string; body: string }> = {
  sent: { heading: "Your message is sent", body: "Thank you. We'll reply as soon as we can." },
  failed: { heading: "Your message wasn't sent", body: "Please try again." },
  limited: {
    heading: "Please wait a moment",
    body: "Too many messages were sent from here. Try again in a few minutes.",
  },
};

/** "sent" only when the route acknowledged a committed enquiry. */
export function outcomeOf(status: number, ok: boolean): { outcome: Outcome; retry: boolean } {
  if (ok) return { outcome: "sent", retry: false };
  if (status === 429) return { outcome: "limited", retry: false };
  return { outcome: "failed", retry: status === 0 || status >= 500 };
}

export function sendLabel(outcome: Outcome): string {
  return outcome === "failed" ? "Try again" : "Send";
}

const Current = createContext<Outcome>("idle");

export function SendLabel() {
  return <>{sendLabel(useContext(Current))}</>;
}

export function Submission({ id }: { id: string }) {
  return (
    <>
      <input type="hidden" name="submission" defaultValue={id} />
      <input hidden tabIndex={-1} autoComplete="off" aria-hidden="true" name="website" />
    </>
  );
}

/** Heading type shared by the page's own heading and the state headings (Figma page 17). */
const HEADING =
  "font-heading text-[36px] leading-[1.14] tracking-[-0.025em] focus:outline-none lg:text-[56px]";

/**
 * `intro` is the page's own heading (and any scaffolded copy after it), shown until a
 * reply arrives; each state then replaces it with the approved heading and sentence.
 */
export function Delivery({ intro, children }: { intro: ReactNode; children: ReactNode }) {
  const root = useRef<HTMLElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const [outcome, setOutcome] = useState<Outcome>("idle");
  useEffect(() => {
    const parent = root.current?.querySelector("form");
    const found = parent?.elements.namedItem("submission");
    if (!parent || !(found instanceof HTMLInputElement)) return;
    const form: HTMLFormElement = parent;
    const input: HTMLInputElement = found;
    const button = form.querySelector("button");
    const controls = form.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>(
      'input:not([type="hidden"]),textarea',
    );
    const slot = "tisan-contact/" + site.id;
    let timer: ReturnType<typeof setTimeout>;
    let waiting: { body: URLSearchParams; attempt: number } | null = null;
    let active = false;
    let disposed = false;
    function lock(busy: boolean, fields = busy) {
      active = busy;
      if (button) button.disabled = busy;
      controls.forEach((control) => {
        control.readOnly = fields;
      });
    }
    function remember(body: URLSearchParams | null) {
      // Retain an unacknowledged submission across reloads of this tab only.
      try {
        if (body) sessionStorage.setItem(slot, body.toString());
        else sessionStorage.removeItem(slot);
      } catch {
        /* Delivery can still proceed with browser storage disabled. */
      }
    }
    async function deliver(body: URLSearchParams, attempt: number) {
      if (disposed) return;
      waiting = null;
      lock(true);
      let status = 0;
      let ok = false;
      try {
        const response = await fetch(form.action, {
          method: "POST",
          body,
          signal: AbortSignal.timeout(15000),
        });
        status = response.status;
        ok = response.ok && (await response.json()).ok === true;
      } catch {
        /* A lost acknowledgement is safe to replay with the same ID. */
      }
      if (disposed) return;
      const next = outcomeOf(status, ok);
      if (next.outcome === "sent") {
        remember(null);
        form.reset();
        input.value = crypto.randomUUID();
        lock(false);
        setOutcome("sent");
        return;
      }
      setOutcome(next.outcome);
      if (next.retry && attempt < 3) {
        // Keep the unacknowledged fields fixed; "Try again" replays them at once.
        waiting = { body, attempt: attempt + 1 };
        timer = setTimeout(
          () => {
            if (waiting) void deliver(waiting.body, waiting.attempt);
          },
          2000 * 2 ** attempt,
        );
        lock(false, true);
      } else {
        if (!next.retry) remember(null);
        lock(false);
      }
    }
    function send(event: Event) {
      event.preventDefault();
      if (active) return;
      if (waiting) {
        clearTimeout(timer);
        void deliver(waiting.body, waiting.attempt);
        return;
      }
      const body = new URLSearchParams();
      new FormData(form).forEach((value, name) => body.set(name, String(value)));
      remember(body);
      void deliver(body, 0);
    }
    form.addEventListener("submit", send);
    let pending: string | null = null;
    try {
      pending = sessionStorage.getItem(slot);
    } catch {
      /* Browser storage can be disabled. */
    }
    if (pending) {
      const body = new URLSearchParams(pending);
      for (const name of ["submission", "name", "email", "message"]) {
        const field = form.elements.namedItem(name);
        if (field instanceof HTMLInputElement || field instanceof HTMLTextAreaElement)
          field.value = body.get(name) || "";
      }
      void deliver(body, 0);
    }
    return () => {
      disposed = true;
      clearTimeout(timer);
      form.removeEventListener("submit", send);
    };
  }, []);
  useEffect(() => {
    if (outcome !== "idle") heading.current?.focus();
  }, [outcome]);
  const shown = outcome === "idle" ? null : OUTCOMES[outcome];
  return (
    <section
      ref={root}
      data-outcome={outcome}
      className="flex flex-col items-start gap-8 px-2 py-12 text-ink lg:gap-12 lg:px-24 lg:py-28"
    >
      {shown ? (
        <>
          <h1 ref={heading} tabIndex={-1} className={HEADING}>
            {shown.heading}
          </h1>
          <p className="text-lg leading-[1.55]">{shown.body}</p>
        </>
      ) : (
        intro
      )}
      {/* The form unmounts only after the route confirmed the enquiry is saved. */}
      <Current.Provider value={outcome}>{outcome === "sent" ? null : children}</Current.Provider>
    </section>
  );
}
