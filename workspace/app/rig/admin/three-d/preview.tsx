"use client";
import type { InfoPoint, Position } from "./info-points";
import { request, within } from "../../request";

import { useEffect, useRef, useState } from "react";

type Stage = { setInfoPoints?(points: InfoPoint[]): void; rotate(value: number): void; zoom(value: number): void; pickPoint?(clientX: number, clientY: number): Position | null; dispose(): void };
type Runtime = { createStage(canvas: HTMLCanvasElement, shapes: unknown[], files: ArrayBuffer[], reduced: boolean): Promise<Stage> };

export function ProductPreview({ id, anchors, onPick, points = [] }: {
  id: string;
  anchors: Record<string, { position_mm: number[]; quaternion: number[] }>;
  onPick?: (position: Position) => void;
  points?: InfoPoint[];
}) {
  const canvas = useRef<HTMLCanvasElement>(null), stage = useRef<Stage | null>(null);
  const alive = useRef(true);
  const latestPoints = useRef(points);
  latestPoints.current = points;
  useEffect(() => { stage.current?.setInfoPoints?.(points); }, [points]);
  const press = useRef<{ x: number; y: number } | null>(null);
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => { alive.current = true; return () => { alive.current = false; stage.current?.dispose(); }; }, []);
  async function open() {
    if (busy || stage.current) return;
    setBusy(true); setStatus("Opening product preview…");
    try {
      const base = "/rig/admin/three-d/file/";
      const bytes = await request(`${base}draft/${id}`, { cache: "no-store" }, async response => {
        if (!response.ok) throw new Error();
        return response.arrayBuffer();
      });
      // Literal same-origin allowlisted route. No remote import or room key in the browser.
      const moduleUrl = base + "runtime.js";
      const runtime = await within(() => import(/* webpackIgnore: true */ moduleUrl)) as Runtime;
      if (!alive.current || !canvas.current) return;
      let accepting = true;
      let next: Stage;
      try { next = await within(async () => {
        const opened = await runtime.createStage(canvas.current!, [{ role: "product", mount: null, review_anchors: anchors, info_points: latestPoints.current }], [bytes], true);
        if (!accepting) opened.dispose();
        return opened;
      }); } finally { accepting = false; }
      if (!alive.current) { next.dispose(); return; }
      stage.current = next;
      next.setInfoPoints?.(latestPoints.current);
      setStatus(onPick ? (next.pickPoint ? "Select a point on the model. With a keyboard, press Enter to place a point at the centre of the view." : "Point placement is unavailable in this preview.") : "Check the product from every side. Coloured marks show the attachment points and their directions.");
    } catch { if (alive.current) setStatus("The preview could not be opened. Try again before approving."); }
    finally { if (alive.current) setBusy(false); }
  }
  function pick(clientX: number, clientY: number) {
    if (!onPick || !stage.current?.pickPoint) return;
    const hit = stage.current.pickPoint(clientX, clientY);
    if (hit) onPick(hit);
    setStatus(hit ? "Point selected." : "Select a spot on the model surface.");
  }
  return <div className="three-preview">
    <button type="button" onClick={open} disabled={busy}>Open product preview</button>
    <div className="rig-3d-viewport"><canvas ref={canvas} tabIndex={0} aria-label="Product preview. Left and right arrows turn it; plus and minus zoom."
      onPointerDown={onPick ? event => {
        press.current = event.isPrimary && event.button === 0 ? { x: event.clientX, y: event.clientY } : null;
      } : undefined}
      onPointerCancel={() => { press.current = null; }}
      onClick={onPick ? event => {
        const start = press.current;
        press.current = null;
        if (start && Math.hypot(event.clientX - start.x, event.clientY - start.y) < 5) pick(event.clientX, event.clientY);
      } : undefined}
      onKeyDown={event => {
        if (onPick && event.key === "Enter") {
          event.preventDefault();
          const bounds = event.currentTarget.getBoundingClientRect();
          pick(bounds.left + bounds.width / 2, bounds.top + bounds.height / 2);
          return;
        }
        if (!["ArrowLeft", "ArrowRight", "+", "-"].includes(event.key)) return;
        event.preventDefault();
        if (event.key === "ArrowLeft" || event.key === "ArrowRight") stage.current?.rotate(event.key === "ArrowLeft" ? -0.25 : 0.25);
        else stage.current?.zoom(event.key === "+" ? 0.85 : 1.15);
      }} /></div>
    <div className="three-controls">
      <button type="button" onClick={() => stage.current?.rotate(-0.25)}>Turn left</button>
      <button type="button" onClick={() => stage.current?.rotate(0.25)}>Turn right</button>
      <button type="button" onClick={() => stage.current?.zoom(0.85)}>Zoom in</button>
      <button type="button" onClick={() => stage.current?.zoom(1.15)}>Zoom out</button>
    </div>
    <p role="status">{status}</p>
  </div>;
}
