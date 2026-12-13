"use client";

import { useRef, useState } from "react";

/** Three rings of photos around the product: 24 + 24 + 16 = 64 (the forge accepts 50 to 70). */
export const RINGS = [
  { shots: 24, step: 15, camera: "low, level with the middle of the product" },
  { shots: 24, step: 15, camera: "higher, looking down at about 30 degrees" },
  { shots: 16, step: 22.5, camera: "high, looking down at about 60 degrees" },
] as const;
export const TOTAL = RINGS.reduce((sum, ring) => sum + ring.shots, 0);
const MINIMUM = 50, MAXIMUM = 70, LONGEST = 3000;

type Shot = { name: string; preview: string; warning: string };
type Props = { jobId: string; action: (form: FormData) => Promise<void> };

export function shotName(product: string, index: number) {
  let ring = 0, left = index;
  while (ring < RINGS.length - 1 && left >= RINGS[ring].shots) { left -= RINGS[ring].shots; ring++; }
  return `${product}-r${ring + 1}-${String(left + 1).padStart(2, "0")}.jpg`;
}

export function where(index: number) {
  let ring = 0, left = index;
  while (ring < RINGS.length - 1 && left >= RINGS[ring].shots) { left -= RINGS[ring].shots; ring++; }
  return { ring, shot: left };
}

/** Shrink to at most 3000 px on the long side and measure light and sharpness. */
export async function prepare(file: File): Promise<{ blob: Blob; warning: string }> {
  const bitmap = await createImageBitmap(file);
  const scale = Math.min(1, LONGEST / Math.max(bitmap.width, bitmap.height));
  const width = Math.round(bitmap.width * scale), height = Math.round(bitmap.height * scale);
  const canvas = document.createElement("canvas"); canvas.width = width; canvas.height = height;
  const context = canvas.getContext("2d"); if (!context) throw new Error("No canvas");
  context.drawImage(bitmap, 0, 0, width, height); bitmap.close();
  // Small grey copy for the checks: average light and edge strength (a blur hint).
  const probe = document.createElement("canvas"); probe.width = probe.height = 256;
  const small = probe.getContext("2d", { willReadFrequently: true }); if (!small) throw new Error("No canvas");
  small.drawImage(canvas, 0, 0, 256, 256);
  const pixels = small.getImageData(0, 0, 256, 256).data;
  const grey = new Float32Array(256 * 256); let light = 0;
  for (let i = 0; i < grey.length; i++) { grey[i] = 0.299 * pixels[i * 4] + 0.587 * pixels[i * 4 + 1] + 0.114 * pixels[i * 4 + 2]; light += grey[i]; }
  light /= grey.length;
  let sum = 0, square = 0, count = 0;
  for (let y = 1; y < 255; y++) for (let x = 1; x < 255; x++) {
    const i = y * 256 + x; const edge = 4 * grey[i] - grey[i - 1] - grey[i + 1] - grey[i - 256] - grey[i + 256];
    sum += edge; square += edge * edge; count++;
  }
  const sharpness = square / count - (sum / count) ** 2;
  const warning = Math.min(width, height) < 1200 ? "This photo is small. Use the main camera at full resolution."
    : light < 45 ? "This photo is dark. Add light or move the lamps closer."
    : light > 235 ? "This photo is very bright. Turn the lamps down or move them back."
    : sharpness < 25 ? "This photo may be blurred. Hold still or use a stand, then retake it."
    : "";
  const blob = await new Promise<Blob | null>(resolve => canvas.toBlob(resolve, "image/jpeg", 0.92));
  if (!blob) throw new Error("No image");
  return { blob, warning };
}

export function CaptureFlow({ jobId, action }: Props) {
  const [product, setProduct] = useState("");
  const [started, setStarted] = useState(false);
  const [shots, setShots] = useState<Shot[]>([]);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState("");
  const camera = useRef<HTMLInputElement>(null), several = useRef<HTMLInputElement>(null);
  const done = shots.length >= TOTAL || shots.length >= MAXIMUM;
  const next = where(shots.length);
  const ring = RINGS[next.ring];

  async function add(files: FileList | null, replace = false) {
    if (!files?.length || busy) return;
    setBusy(true);
    try {
      let list = replace ? shots.slice(0, -1) : [...shots];
      for (const file of Array.from(files)) {
        if (list.length >= MAXIMUM) break;
        const name = shotName(product, list.length);
        setStatus(`Saving photo ${list.length + 1}…`);
        const { blob, warning } = await prepare(file);
        const response = await fetch(`/rig/admin/three-d/upload?name=${encodeURIComponent(name)}`, {
          method: "POST", body: blob, headers: { "content-type": "image/jpeg" }, cache: "no-store" });
        const result = await response.json().catch(() => ({ saved: false }));
        if (!response.ok || !result.saved) throw new Error(result.error || "The photo could not be saved.");
        list = [...list, { name, preview: URL.createObjectURL(blob), warning }];
        setShots(list);
      }
      const last = list[list.length - 1];
      setStatus(last?.warning ? last.warning : `Saved ${list.length} of ${TOTAL} photos.`);
    } catch (error) {
      setStatus(error instanceof Error && error.message ? error.message : "The photo could not be saved. Try again.");
    } finally {
      setBusy(false);
      if (camera.current) camera.current.value = "";
      if (several.current) several.current.value = "";
    }
  }

  if (!started) return <>
    <section>
      <h2>Before you start</h2>
      <ul>
        <li><strong>Prepare the product.</strong> Use ordinary studio equipment, such as a camera bag or light panel. Disconnect power and secure loose cables before photographing it.</li>
        <li><strong>Turntable.</strong> Any turntable or lazy susan with marks every 15 degrees (24 marks). Put the product in the middle.</li>
        <li><strong>Light.</strong> Two soft, even lamps (LED panels with diffusers), one each side, the same height as the product. Switch off ceiling lights and keep out of direct sunlight.</li>
        <li><strong>Shiny or black metal.</strong> Put polarising film on the lamps and a polarising filter on the camera, then turn the camera filter until reflections disappear. For very shiny parts, a temporary matte scanning spray helps; it wipes or fades away afterwards.</li>
        <li><strong>Background.</strong> Plain matte grey or white card behind and under the product. No patterns.</li>
        <li><strong>Camera.</strong> A phone or camera on a stand, the product filling about two thirds of the picture. Do not zoom or change the distance during a ring.</li>
        <li><strong>Measure.</strong> Measure the product&apos;s width, height and depth in millimetres. You enter them at the end; they set the real size in 3D and in AR.</li>
      </ul>
    </section>
    <section>
      <h2>Which product?</h2>
      <form onSubmit={event => { event.preventDefault(); if (/^[A-Za-z0-9][A-Za-z0-9_.-]{0,40}$/.test(product)) setStarted(true); }}>
        <label>Product code<input value={product} onChange={event => setProduct(event.target.value.trim())} required maxLength={40} pattern="[A-Za-z0-9][A-Za-z0-9_.\-]*" /></label>
        <button type="submit">Start photographing</button>
      </form>
    </section>
  </>;

  return <>
    <section aria-live="polite">
      <h2>{done ? "All photos taken" : `Ring ${next.ring + 1} of ${RINGS.length}: photo ${next.shot + 1} of ${ring.shots}`}</h2>
      <div className="three-progress" role="progressbar" aria-valuemin={0} aria-valuemax={TOTAL} aria-valuenow={shots.length}>
        <span style={{ width: `${Math.min(100, (shots.length / TOTAL) * 100)}%` }} />
      </div>
      {!done ? <div className="three-capture-plan">
        <p>Camera {ring.camera}. {next.shot === 0 ? "Start with the front of the product facing the camera." : `Turn the turntable ${ring.step} degrees, then take the next photo.`}</p>
        <input ref={camera} type="file" accept="image/*" capture="environment" hidden onChange={event => void add(event.target.files)} />
        <input ref={several} type="file" accept="image/jpeg,image/png" multiple hidden onChange={event => void add(event.target.files)} />
        <div className="three-controls">
          <button type="button" disabled={busy} onClick={() => camera.current?.click()}>Take photo {shots.length + 1}</button>
          <button type="button" disabled={busy} onClick={() => several.current?.click()}>Add photos from a camera</button>
          {shots.length ? <button type="button" disabled={busy} onClick={() => { setShots(shots.slice(0, -1)); setStatus("Last photo removed. Take it again."); }}>Retake last photo</button> : null}
        </div>
      </div> : null}
      {status ? <p role="status" className="three-notice">{status}</p> : null}
      <ul className="three-shots">{shots.map(shot => <li key={shot.name}><img src={shot.preview} alt={shot.name} title={shot.warning || shot.name} /></li>)}</ul>
    </section>
    {shots.length >= MINIMUM ? <section>
      <h2>Prepare the 3D view</h2>
      <p>{shots.length} photos are saved. Enter the measurements and send the product for preparation. It comes back for your review with studio photos and a turntable video.</p>
      <form action={action}>
        <input type="hidden" name="operation" value="submit" /><input type="hidden" name="jobId" value={jobId} />
        <input type="hidden" name="product" value={product} /><input type="hidden" name="source" value="scan" />
        <input type="hidden" name="files" value={shots.map(shot => shot.name).join("\n")} />
        <div className="three-fields">{[["Width", "width"], ["Height", "height"], ["Depth", "depth"]].map(([label, name]) =>
          <label key={name}>{label} (mm)<input name={name} type="number" min="0.01" max="100000" step="0.01" required /></label>)}</div>
        <label>Measured attachment points<textarea name="anchors" required rows={3} maxLength={8000} defaultValue="centre, 0, 0, 0, 0, 0, 0, 1" /></label>
        <p>One point per line: name, X, Y, Z in millimetres, then four rotation values. Keep the single centre point if no parts attach to this product.</p>
        <label>Maximum preparation cost (USD)<input name="limit" type="number" min="0" max="100" step="0.01" defaultValue="0" required /></label>
        <button type="submit">Prepare product view</button>
      </form>
    </section> : null}
  </>;
}
