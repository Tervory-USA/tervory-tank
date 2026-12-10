"use client";

import { useRef, useState } from "react";
import { saveInfoPoints } from "./actions";
import { MAX_POINTS, MAX_TEXT, MAX_TITLE, validPoints, type InfoPoint, type Position } from "./info-points";
import { ProductPreview } from "./preview";

export function InfoPointEditor({ id, saved }: { id: string; saved: InfoPoint[] }) {
  const [previous, setPrevious] = useState(saved);
  const [points, setPoints] = useState(saved);
  const [message, setMessage] = useState("");
  const [saving, setSaving] = useState(false);
  const inFlight = useRef(false);
  const dirty = JSON.stringify(points) !== JSON.stringify(previous);

  function place(position: Position) {
    if (inFlight.current) return;
    if (points.length >= MAX_POINTS) { setMessage(`A model can have up to ${MAX_POINTS} points.`); return; }
    setPoints(current => [...current, { position_mm: position, title: "", text: "" }]);
    setMessage("Enter a title and description for the new point.");
  }
  function change(index: number, key: "title" | "text", value: string) {
    setPoints(current => current.map((point, i) => i === index ? { ...point, [key]: value } : point));
  }
  async function save() {
    if (inFlight.current || !dirty || !validPoints(points)) return;
    inFlight.current = true;
    setSaving(true);
    const updated = points.map(point => ({ ...point, title: point.title.trim(), text: point.text.trim() }));
    try {
      if (await saveInfoPoints(id, previous, updated)) {
        setPoints(updated);
        setPrevious(updated);
        setMessage("Info points saved.");
      } else {
        setMessage("Save failed. Refresh to check for changes before trying again.");
      }
    } catch { setMessage("Save could not be confirmed. Refresh to check the saved points."); }
    finally { inFlight.current = false; setSaving(false); }
  }

  return <>
    <ProductPreview id={id} anchors={{}} onPick={place} />
    <form onSubmit={event => { event.preventDefault(); void save(); }}>
      {points.map((point, i) => <fieldset key={i} disabled={saving}>
        <legend>Point {i + 1}</legend>
        <label>Title<input required maxLength={MAX_TITLE} value={point.title}
          onChange={event => change(i, "title", event.target.value)} /></label>
        <label>Description<textarea required maxLength={MAX_TEXT} value={point.text}
          onChange={event => change(i, "text", event.target.value)} /></label>
        <button type="button" onClick={() => setPoints(current => current.filter((_, index) => index !== i))}>Remove point {i + 1}</button>
      </fieldset>)}
      <button type="submit" disabled={saving || !dirty || !validPoints(points)}>Save info points</button>
      <p role="status">{message}</p>
    </form>
  </>;
}
