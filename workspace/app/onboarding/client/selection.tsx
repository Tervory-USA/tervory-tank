"use client";
import { useState, type FormEvent, type ReactNode } from "react";
import { StoreProgress } from "./store";
import type { Catalogue } from "./model";

type Props = { catalogue: Catalogue; words: Record<string, string>; termsUrl: string; organisation: ReactNode };

export function Selection({ catalogue, words, termsUrl, organisation }: Props) {
  const [state, setState] = useState(catalogue);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [teamMessage, setTeamMessage] = useState("");
  async function advance(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setProblem("");
    setBusy(true);
    try {
      const org = state.current === "organisation";
      const result = await fetch("/api/workspace/signon/" + (org ? "organisation" : "products"), {
        method: "POST", headers: { "content-type": "application/json" }, redirect: "error",
        body: JSON.stringify(org ? {} : { products: form.getAll("product"), accepted: form.has("terms"), terms_version: state.terms_version }),
      });
      if (!result.ok) {
        const key = (await result.json())?.key;
        setProblem(typeof key === "string" && key.startsWith("signon.") && words[key.slice(7)] ? words[key.slice(7)] : words.products_unavailable);
        return;
      }
      const saved = await fetch("/api/workspace/signon/products", { cache: "no-store", redirect: "error" });
      if (!saved.ok) throw Error();
      setState(await saved.json());
    } catch { setProblem(words.products_unavailable); } finally { setBusy(false); }
  }
  async function invite(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    setBusy(true);
    try {
      const reply = await fetch("/api/workspace/signon/team", { method: "POST", headers: { "content-type": "application/json" },
        body: JSON.stringify(Object.fromEntries(new FormData(form))), redirect: "error" });
      setTeamMessage(reply.ok ? words.check_email : words.invite_unavailable);
      if (reply.ok) form.reset();
    } catch { setTeamMessage(words.invite_unavailable); } finally { setBusy(false); }
  }
  return <main><h1>{words[state.current]}</h1>
    {state.current !== "store" && <form method="post" onSubmit={advance}>
      {state.current === "organisation" ? organisation : <>
        <fieldset><legend>{words.products}</legend>{state.products.map(product =>
          <label key={product.agent}><input type="checkbox" name="product" value={product.agent}
            disabled={!product.self_serve} defaultChecked={product.active} />{words["product." + product.agent]}</label>
        )}</fieldset>
        <a href={termsUrl} target="_blank" rel="noreferrer">{words.terms}</a>
        <label><input name="terms" type="checkbox" required />{words.accept_terms}</label>
      </>}
      <button disabled={busy || (state.current === "products" && !state.terms_version)}>{words.continue}</button>
    </form>}
    {state.current === "store" && state.products.some(p => p.active && (p.agent === "zinzan" || p.agent === "rig")) &&
      <StoreProgress words={words} videoProduct={state.products.some(p => p.agent === "zinzan" && p.active)} />}
    {problem && <p role="alert">{problem}</p>}
    <details><summary>{words.team}</summary><form method="post" action="/api/workspace/signon/team" onSubmit={invite}>
      <label>{words.first_name}<input name="first_name" autoComplete="given-name" required /></label>
      <label>{words.last_name}<input name="last_name" autoComplete="family-name" required /></label>
      <label>{words.email}<input name="email" type="email" autoComplete="email" required /></label>
      <label>{words.role}<select name="role"><option value="member">{words.member}</option><option value="org_admin">{words.org_admin}</option></select></label>
      <button disabled={busy}>{words.invite}</button>
    </form><p role="status">{teamMessage}</p></details>
  </main>;
}
