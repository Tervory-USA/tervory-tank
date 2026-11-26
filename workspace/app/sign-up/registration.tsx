"use client";
import { useRef, useState, type FormEvent } from "react";
import type { RegistrationWording } from "./wording";
export function Registration({ words }: { words: RegistrationWording }) {
  const sending = useRef(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<keyof RegistrationWording | null>(null);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (sending.current) return;
    sending.current = true;
    setBusy(true);
    const form = event.currentTarget;
    try {
      const reply = await fetch("/api/private-registration", { method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify(Object.fromEntries(new FormData(form))), cache: "no-store", redirect: "error" });
      const key = reply.status === 202 ? "check_email" : reply.status === 429 ? "registration_limited" :
        reply.status === 422 ? "invalid_contact" : "registration_unavailable";
      setMessage(key);
      if (reply.status === 202) form.reset();
    } catch {
      setMessage("registration_unavailable");
    } finally {
      sending.current = false;
      setBusy(false);
    }
  }
  return <section><h1>{words.heading}</h1>
    {message !== "check_email" && <form method="post" action="/api/private-registration" onSubmit={submit}>
      <label>{words.first_name}<input autoComplete="given-name" name="first_name" required /></label>
      <label>{words.last_name}<input autoComplete="family-name" name="last_name" required /></label>
      <label>{words.email}<input autoComplete="email" type="email" name="email" required /></label>
      <button disabled={busy} type="submit">{words.submit}</button>
    </form>}
    <p role="status">{message && words[message]}</p>
  </section>;
}
