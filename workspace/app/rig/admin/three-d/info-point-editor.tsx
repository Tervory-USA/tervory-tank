"use client";

import { useEffect, useRef, useState } from "react";
import { loadInfoPoints, saveInfoPoints } from "./actions";
import { MAX_POINTS, MAX_TEXT, MAX_TITLE, validPoints, type InfoPoint, type Position } from "./info-points";
import { ProductPreview } from "./preview";
import { useUnsavedPoints } from "./unsaved-points";

export function InfoPointEditor({ id, saved, modelSha256 }: { id: string; saved: InfoPoint[]; modelSha256?: string }) {
  const [previous, setPrevious] = useState(saved);
  const [points, setPoints] = useState(saved);
  const [history, setHistory] = useState<InfoPoint[][]>([]);
  const [moving, setMoving] = useState<number | null>(null);
  const [preview, setPreview] = useState(false);
  const [message, setMessage] = useState("");
  const [saving, setSaving] = useState(false);
  const inFlight = useRef(false);
  const root = useRef<HTMLDivElement>(null);
  const titles = useRef<Array<HTMLInputElement | null>>([]);
  const focusTitle = useRef<number | null>(null);
  const [latest, setLatest] = useState<InfoPoint[] | null>(null);
  useEffect(() => {
    if (focusTitle.current !== null) {
      if (focusTitle.current < 0) root.current?.querySelector<HTMLButtonElement>(".three-preview button")?.focus();
      else titles.current[focusTitle.current]?.focus();
      focusTitle.current = null;
    }
  }, [points]);
  const dirty = JSON.stringify(points) !== JSON.stringify(previous);
  useUnsavedPoints(dirty);

  function edit(next: InfoPoint[]) {
    if (inFlight.current) return;
    setHistory(current => [...current.slice(-49), points]);
    setPoints(next);
  }
  function place(position: Position) {
    if (inFlight.current || preview) return;
    if (moving !== null) {
      focusTitle.current = moving;
      edit(points.map((point, i) => i === moving ? { ...point, position_mm: position } : point));
      setMoving(null); setMessage("Point moved. Preview it before saving."); return;
    }
    if (points.length >= MAX_POINTS) { setMessage(`A model can have up to ${MAX_POINTS} points.`); return; }
    focusTitle.current = points.length;
    edit([...points, { id: crypto.randomUUID(), position_mm: position, title: "", text: "" }]);
    setMessage("Enter a title and description for the new point.");
  }
  function change(index: number, key: "title" | "text", value: string) {
    edit(points.map((point, i) => i === index ? { ...point, [key]: value } : point));
  }
  function reorder(index: number, offset: number) {
    const next = [...points];
    [next[index], next[index + offset]] = [next[index + offset], next[index]];
    edit(next); setMoving(null);
  }
  async function checkLatest() {
    if (inFlight.current) return;
    inFlight.current = true; setSaving(true);
    try {
      const result = await loadInfoPoints(id, modelSha256);
      setLatest(result);
      setMessage(result === null ? "Saved points could not be checked. Your edits are still here." :
        "Latest saved points loaded below. Your attempted edits have not changed. Compare them before choosing what to save.");
    } catch { setLatest(null); setMessage("Saved points could not be checked. Your edits are still here."); }
    finally { inFlight.current = false; setSaving(false); }
  }
  async function discardAndReopen() {
    if (inFlight.current || !window.confirm("Discard this model's unsaved point edits and reopen its latest saved points?")) return;
    inFlight.current = true; setSaving(true);
    try {
      const result = await loadInfoPoints(id, modelSha256);
      if (result === null) { setMessage("Saved points could not be checked. Your edits are still here."); return; }
      setPoints(result); setPrevious(result); setHistory([]); setLatest(null); setMoving(null); setPreview(false);
      focusTitle.current = result.length ? 0 : -1;
      setMessage("Unsaved edits discarded. Latest saved points reopened.");
    } catch { setMessage("Saved points could not be checked. Your edits are still here."); }
    finally { inFlight.current = false; setSaving(false); }
  }
  async function save(expected = previous) {
    if (inFlight.current || !dirty || !validPoints(points)) return;
    inFlight.current = true;
    setSaving(true);
    const updated = points.map(point => ({ ...point, id: point.id ?? crypto.randomUUID(), title: point.title.trim(), text: point.text.trim() }));
    try {
      if (await saveInfoPoints(id, expected, updated, modelSha256)) {
        setPoints(updated); setPrevious(updated); setMoving(null); setLatest(null);
        setMessage("Info points saved.");
      } else {
        setMessage("Save failed. Your edits are still here. Check latest saved points to compare changes before trying again.");
      }
    } catch { setMessage("Save could not be confirmed. Your edits are still here. Check latest saved points before trying again."); }
    finally { inFlight.current = false; setSaving(false); }
  }

  return <div ref={root}>
    <p>Points belong to this approved model version. A replacement model starts with no points.</p>
    <div className="three-controls">
      <button type="button" aria-pressed={preview} disabled={saving} onClick={() => { setPreview(!preview); setMoving(null); }}>
        {preview ? "Continue editing points" : "Preview points"}</button>
      <button type="button" disabled={saving || !history.length} onClick={() => {
        setPoints(history[history.length - 1]); setHistory(history.slice(0, -1)); setMoving(null); setMessage("Last edit undone. Save to apply the recovery.");
      }}>Undo last edit</button>
      <button type="button" disabled={saving || !dirty} onClick={() => { edit(previous); setMoving(null); setMessage("Restored the last saved points."); }}>Restore saved points</button>
    </div>
    {dirty && <p role="status">You have unsaved point edits. Save before leaving. Browser warnings cannot protect edits if the browser or device closes unexpectedly.</p>}
    <div className="three-controls">
      <button type="button" disabled={saving} onClick={() => void checkLatest()}>Check latest saved points</button>
      <button type="button" disabled={saving || !dirty} onClick={() => void discardAndReopen()}>Discard unsaved edits and reopen saved points</button>
    </div>
    {latest !== null && <section aria-label="Latest saved points">
      <h4>Latest saved points</h4>
      <p>Your edits remain in the form below. Saving them over this list replaces the entire checked list; later changes will still block the save.</p>
      {!latest.length ? <p>No points are currently saved.</p> : <ol>{latest.map((point, index) => <li key={point.id ?? index}>
        <strong>{point.title}</strong><p>{point.text}</p><p>Position (mm): {point.position_mm.map(value => value.toFixed(1)).join(", ")}</p>
      </li>)}</ol>}
      <div className="three-controls">
        <button type="button" disabled={saving} onClick={() => {
          edit(latest); setPrevious(latest); setLatest(null); setMoving(null);
          setMessage("Latest saved points loaded into the form. Undo last edit restores your attempted edits.");
        }}>Use latest saved points</button>
        <button type="button" disabled={saving || !dirty || !validPoints(points)} onClick={() => void save(latest)}>Save my edits over checked version</button>
      </div>
    </section>}
    {moving !== null && <p role="status">Select a new position for point {moving + 1}, or <button type="button" onClick={() => setMoving(null)}>Cancel move</button>.</p>}
    <ProductPreview id={id} anchors={{}} points={points} onPick={preview || saving ? undefined : place} />
    <form onSubmit={event => { event.preventDefault(); void save(); }}>
      {points.map((point, i) => <fieldset key={point.id ?? i} disabled={saving || preview}>
        <legend>Point {i + 1}</legend>
        <label>Title<input ref={element => { titles.current[i] = element; }} required maxLength={MAX_TITLE} value={point.title}
          onChange={event => change(i, "title", event.target.value)} /></label>
        <label>Description<textarea required maxLength={MAX_TEXT} value={point.text}
          onChange={event => change(i, "text", event.target.value)} /></label>
        <p>Position (mm): {point.position_mm.map(value => value.toFixed(1)).join(", ")}</p>
        <div className="three-controls">
          <button type="button" aria-pressed={moving === i} onClick={() => { setMoving(i); root.current?.querySelector("canvas")?.focus(); setMessage("Tap the model, or focus it and press Enter, to move this point."); }}>Move point {i + 1}</button>
          <button type="button" disabled={i === 0} onClick={() => reorder(i, -1)}>Move point {i + 1} earlier</button>
          <button type="button" disabled={i === points.length - 1} onClick={() => reorder(i, 1)}>Move point {i + 1} later</button>
          <button type="button" onClick={() => { edit(points.filter((_, index) => index !== i)); setMoving(null); setMessage("Point removed. Undo last edit can recover it, including after saving."); }}>Remove point {i + 1}</button>
        </div>
      </fieldset>)}
      <button type="submit" disabled={saving || !dirty || !validPoints(points)}>Save info points</button>
      <p role="status">{message}</p>
    </form>
  </div>;
}
