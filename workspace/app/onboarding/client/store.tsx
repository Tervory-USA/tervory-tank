"use client";
import { useCallback, useEffect, useState } from "react";

type Receipt = {
  connection: "connected" | "pending";
  store: string | null;
  catalogue: "done" | "needs_attention" | "pending";
  counts: { added: number; updated: number; rejected: number } | null;
};

export function StoreProgress({ words, videoProduct }: { words: Record<string, string>; videoProduct: boolean }) {
  const [receipt, setReceipt] = useState<Receipt | null>(null);
  const [error, setError] = useState(false);
  const [reading, setReading] = useState(true);
  const read = useCallback(async (signal?: AbortSignal) => {
    setError(false);
    setReading(true);
    try {
      const result = await fetch("/api/workspace/signon/store", { cache: "no-store", redirect: "error", signal });
      if (!result.ok) throw Error();
      const saved: Receipt = await result.json();
      if (!signal?.aborted) setReceipt(saved);
    } catch {
      if (!signal?.aborted) { setError(true); setReceipt(null); }
    } finally {
      if (!signal?.aborted) setReading(false);
    }
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    void read(controller.signal);
    return () => controller.abort();
  }, [read]);
  return <section aria-busy={reading}>
    <div aria-live="polite">{receipt && <>
      <p>{words[receipt.connection]} {receipt.store}</p>
      <h2>{words.catalogue}</h2><p>{words[receipt.catalogue]}</p>
      {receipt.counts && <dl>{(["added", "updated", "rejected"] as const).map(key =>
        <div key={key}><dt>{words[key]}</dt><dd>{receipt.counts![key]}</dd></div>)}</dl>}
    </>}</div>
    <details><summary>{words.setup_summary}</summary>
      <dl>
        <div><dt>{words.products}</dt><dd>{words.active}</dd></div>
        <div><dt>{words.store}</dt><dd>{words[receipt?.connection ?? "unverified"]}</dd></div>
        <div><dt>{words.catalogue}</dt><dd>{words[receipt?.catalogue ?? "unverified"]}</dd></div>
        {videoProduct && ["videos", "moments", "kiosk", "device_test"].map(step =>
          <div key={step}><dt>{words[step]}</dt><dd>{words.unverified}</dd></div>)}
      </dl>
    </details>
    {error && <p role="alert">{words.context_unavailable}</p>}
    <button disabled={reading} onClick={() => void read()}>{words.refresh}</button>
  </section>;
}
