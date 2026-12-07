"use client";

import Link from "next/link";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { checkQuote, LIMITS, outcomeOf, WORDS, type ItemType, type Outcome } from "./fields";

type Item = { key: number; type: ItemType; description: string; quantity: string; notes: string };

const FIELD = "min-h-12 w-full border border-line bg-paper px-3";
const HEADING =
  "font-heading text-[36px] leading-[1.14] tracking-[-0.025em] focus:outline-none lg:text-[56px]";

function newItem(key: number): Item {
  return { key, type: "product", description: "", quantity: "1", notes: "" };
}

function Choice<T extends string>({
  legend,
  name,
  value,
  options,
  onChange,
  disabled,
}: {
  legend: string;
  name: string;
  value: T;
  options: { value: T; label: string }[];
  onChange: (value: T) => void;
  disabled: boolean;
}) {
  return (
    <fieldset className="grid gap-2">
      <legend>{legend}</legend>
      <div className="flex flex-wrap gap-3">
        {options.map((option) => (
          <label
            key={option.value}
            className="flex min-h-11 items-center gap-2 border border-line px-3"
          >
            <input
              type="radio"
              name={name}
              value={option.value}
              checked={value === option.value}
              onChange={() => onChange(option.value)}
              disabled={disabled}
            />
            {option.label}
          </label>
        ))}
      </div>
    </fieldset>
  );
}

/** The public quote request form: no menu, no sign-in. Entries stay in place if sending fails. */
export function QuoteForm({ shop, privacy }: { shop: string; privacy: boolean }) {
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [phone, setPhone] = useState("");
  const [company, setCompany] = useState("");
  const [reply, setReply] = useState<"email" | "phone">("email");
  const [items, setItems] = useState<Item[]>([newItem(1)]);
  const [outcome, setOutcome] = useState<Outcome>("idle");
  const submission = useRef<string>("");
  const heading = useRef<HTMLHeadingElement>(null);
  const phoneField = useRef<HTMLInputElement>(null);
  const busy = outcome === "sending";

  useEffect(() => {
    if (!submission.current) submission.current = crypto.randomUUID();
  }, []);
  useEffect(() => {
    if (outcome !== "idle" && outcome !== "sending") heading.current?.focus();
  }, [outcome]);
  useEffect(() => {
    phoneField.current?.setCustomValidity(
      reply === "phone" && !phone.trim() ? WORDS.invalid.phone : "",
    );
  }, [reply, phone]);

  function update(key: number, change: Partial<Item>) {
    setItems((current) =>
      current.map((item) => (item.key === key ? { ...item, ...change } : item)),
    );
  }

  async function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const website = (event.currentTarget.elements.namedItem("website") as HTMLInputElement | null)
      ?.value;
    const request = {
      submission: submission.current || crypto.randomUUID(),
      contact: { name, email, phone, company, reply_method: reply },
      items: items.map((item) => ({
        type: item.type,
        description: item.description,
        quantity: Number(item.quantity),
        notes: item.notes,
      })),
      ...(website ? { website } : {}),
    };
    submission.current = request.submission;
    if (!checkQuote(request)) {
      event.currentTarget.reportValidity();
      return;
    }
    setOutcome("sending");
    let status = 0;
    let ok = false;
    try {
      const response = await fetch("/api/quote", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(request),
        signal: AbortSignal.timeout(15000),
      });
      status = response.status;
      ok = response.ok && (await response.json()).ok === true;
    } catch {
      /* A lost acknowledgement is safe to replay with the same submission. */
    }
    const next = outcomeOf(status, ok);
    if (next === "sent") submission.current = crypto.randomUUID();
    setOutcome(next);
  }

  if (outcome === "sent") {
    return (
      <section aria-live="polite">
        <h1 ref={heading} tabIndex={-1} className={HEADING}>
          {WORDS.sent.heading}
        </h1>
        <p className="mt-3">{WORDS.sent.body(shop)}</p>
      </section>
    );
  }

  const notice = outcome === "failed" ? WORDS.failed : outcome === "limited" ? WORDS.limited : null;
  return (
    <section>
      {notice ? (
        <div aria-live="polite">
          <h1 ref={heading} tabIndex={-1} className={HEADING}>
            {notice.heading}
          </h1>
          <p className="mt-3">{notice.body}</p>
        </div>
      ) : (
        <h1 className={HEADING}>{WORDS.title}</h1>
      )}
      <form onSubmit={send} className="mt-6 grid gap-6 lg:grid-cols-2" aria-busy={busy}>
        <fieldset className="grid content-start gap-3 border border-line p-4">
          <legend className="font-heading text-2xl">{WORDS.contact}</legend>
          <label htmlFor="quote-name">{WORDS.name}</label>
          <input
            id="quote-name"
            className={FIELD}
            autoComplete="name"
            required
            maxLength={LIMITS.name}
            value={name}
            onChange={(e) => setName(e.target.value)}
            readOnly={busy}
          />
          <label htmlFor="quote-email">{WORDS.email}</label>
          <input
            id="quote-email"
            type="email"
            className={FIELD}
            autoComplete="email"
            required
            maxLength={LIMITS.email}
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            readOnly={busy}
          />
          <label htmlFor="quote-phone">{WORDS.phone}</label>
          <input
            id="quote-phone"
            ref={phoneField}
            type="tel"
            className={FIELD}
            autoComplete="tel"
            maxLength={LIMITS.phone}
            required={reply === "phone"}
            value={phone}
            onChange={(e) => setPhone(e.target.value)}
            readOnly={busy}
          />
          <label htmlFor="quote-company">{WORDS.company}</label>
          <input
            id="quote-company"
            className={FIELD}
            autoComplete="organization"
            maxLength={LIMITS.company}
            value={company}
            onChange={(e) => setCompany(e.target.value)}
            readOnly={busy}
          />
          <Choice
            legend={WORDS.reply}
            name="quote-reply"
            value={reply}
            onChange={setReply}
            disabled={busy}
            options={[
              { value: "email", label: WORDS.email },
              { value: "phone", label: WORDS.phone },
            ]}
          />
        </fieldset>
        <fieldset className="grid content-start gap-4 border border-line p-4">
          <legend className="font-heading text-2xl">{WORDS.items}</legend>
          {items.map((item, index) => (
            <fieldset key={item.key} className="grid gap-3">
              <legend>{WORDS.item(index + 1)}</legend>
              <Choice
                legend={WORDS.type}
                name={`quote-type-${item.key}`}
                value={item.type}
                onChange={(type) => update(item.key, { type })}
                disabled={busy}
                options={[
                  { value: "product", label: WORDS.product },
                  { value: "service", label: WORDS.service },
                ]}
              />
              <label htmlFor={`quote-description-${item.key}`}>{WORDS.description}</label>
              <input
                id={`quote-description-${item.key}`}
                className={FIELD}
                required
                maxLength={LIMITS.description}
                value={item.description}
                onChange={(e) => update(item.key, { description: e.target.value })}
                onInvalid={(e) => e.currentTarget.setCustomValidity(WORDS.invalid.description)}
                onInput={(e) => e.currentTarget.setCustomValidity("")}
                readOnly={busy}
              />
              <label htmlFor={`quote-quantity-${item.key}`}>{WORDS.quantity}</label>
              <input
                id={`quote-quantity-${item.key}`}
                type="number"
                inputMode="numeric"
                className={FIELD}
                required
                min={1}
                max={LIMITS.quantity}
                step={1}
                value={item.quantity}
                onChange={(e) => update(item.key, { quantity: e.target.value })}
                onInvalid={(e) => e.currentTarget.setCustomValidity(WORDS.invalid.quantity)}
                onInput={(e) => e.currentTarget.setCustomValidity("")}
                readOnly={busy}
              />
              <label htmlFor={`quote-notes-${item.key}`}>{WORDS.notes}</label>
              <textarea
                id={`quote-notes-${item.key}`}
                rows={3}
                className={`${FIELD} py-2`}
                maxLength={LIMITS.notes}
                value={item.notes}
                onChange={(e) => update(item.key, { notes: e.target.value })}
                readOnly={busy}
              />
              {items.length > 1 && (
                <button
                  type="button"
                  className="min-h-11 justify-self-start underline"
                  onClick={() =>
                    setItems((current) => current.filter((other) => other.key !== item.key))
                  }
                  disabled={busy}
                >
                  {WORDS.remove}
                </button>
              )}
            </fieldset>
          ))}
          {items.length < LIMITS.items && (
            <button
              type="button"
              className="min-h-11 justify-self-start underline"
              onClick={() =>
                setItems((current) => [
                  ...current,
                  newItem(Math.max(...current.map((i) => i.key)) + 1),
                ])
              }
              disabled={busy}
            >
              {WORDS.add}
            </button>
          )}
        </fieldset>
        <input hidden tabIndex={-1} autoComplete="off" aria-hidden="true" name="website" />
        <div className="grid gap-3 lg:col-span-2">
          <button
            type="submit"
            className="inline-flex min-h-12 w-full max-w-xs items-center bg-ink px-4 py-3 text-left text-paper"
            disabled={busy}
          >
            {busy ? WORDS.sending : outcome === "failed" ? WORDS.retry : WORDS.send}
          </button>
          {privacy && (
            <Link href="/privacy" className="underline">
              {WORDS.privacy}
            </Link>
          )}
        </div>
      </form>
    </section>
  );
}
