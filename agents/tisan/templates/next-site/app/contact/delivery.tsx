"use client";

import { useEffect, useRef, useState } from "react";
import site from "../../lib/enquiry-site.json";

export function Delivery({ submission }: { submission: string }) {
  const key = useRef<HTMLInputElement>(null);
  const [status, setStatus] = useState("");
  useEffect(() => {
    const input = key.current;
    const form = input?.form;
    if (!input || !form) return;
    const button = form.querySelector("button");
    const controls = form.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>(
      'input:not([type="hidden"]),textarea',
    );
    const slot = "tisan-contact/" + site.id;
    let timer: ReturnType<typeof setTimeout>;
    let active = false;
    let disposed = false;
    function lock(busy: boolean) {
      active = busy;
      if (button) button.disabled = busy;
      controls.forEach((control) => {
        control.readOnly = busy;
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
      if (!form || !input || disposed) return;
      lock(true);
      let retry = true;
      try {
        const response = await fetch(form.action, {
          method: "POST",
          body,
          signal: AbortSignal.timeout(15000),
        });
        if (disposed) return;
        if (response.ok && (await response.json()).ok === true) {
          remember(null);
          form.reset();
          input.value = crypto.randomUUID();
          setStatus('{"ok":true}');
          lock(false);
          return;
        }
        retry = response.status >= 500;
      } catch {
        /* A lost acknowledgement is safe to replay with the same ID. */
      }
      if (disposed) return;
      setStatus('{"ok":false}');
      if (retry && attempt < 3) {
        timer = setTimeout(() => void deliver(body, attempt + 1), 2000 * 2 ** attempt);
      } else {
        if (!retry) remember(null);
        lock(false);
      }
    }
    function send(event: Event) {
      event.preventDefault();
      if (active || !form) return;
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
  return (
    <>
      <input ref={key} type="hidden" name="submission" defaultValue={submission} />
      <input hidden tabIndex={-1} autoComplete="off" aria-hidden="true" name="website" />
      <output aria-live="polite">{status}</output>
    </>
  );
}
