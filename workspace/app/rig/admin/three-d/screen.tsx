import { InfoPointEditor } from "./info-point-editor";
import type { InfoPoint } from "./info-points";
import { ProductPreview } from "./preview";
import { PACKSHOTS, STUDIO_LABELS } from "./studio";

export type ProductJob = {
  id: string; product_id: string; status: string; reason: string | null;
  info_points?: InfoPoint[];
  capture_provenance?: {format:"rig-capture-result/1";capture_id:string;handoff_version:number;source_revision:number;manifest_sha256:string;evidence_kind:"deterministic-fixture"|"local-cpu"|"brain-photogrammetry"} | null;
  report: { sha256?: string; dimensions_mm: number[]; anchors: Record<string, { position_mm: number[]; quaternion: number[] }>; studio?: string[] } | null;
};
type Props = {
  jobs: ProductJob[]; enabled: boolean; fewPhotos?: boolean; error?: string; notice?: string;
  jobId: string; action: (form: FormData) => Promise<void>;
};
const LABELS: Record<string, string> = { queued: "Waiting", running: "Preparing", draft: "Ready to review", approved: "Approved", failed: "Could not prepare" };
const NOTICES: Record<string, string> = {
  submit: "The product is being prepared. Refresh to check its progress.",
  approve: "The product view was approved.", mounts: "The attachment points were saved.",
  reset: "Reset requested. The connected terminal will clear on its next check.",
  finishes: "The finishes were saved. Shoppers see them in the 3D view.",
  failed: "The request could not be completed. Check the details and try again. No success was confirmed.",
};

/** Packshots (transparent PNG and white JPEG) and the turntable video for one product. */
function StudioMedia({ job }: { job: ProductJob }) {
  const files = new Set(job.report?.studio ?? []);
  if (!files.size) return null;
  const base = `/rig/admin/three-d/file/studio/${job.id}/`;
  return <div className="three-studio">
    <h4>Product images and video</h4>
    <ul>{PACKSHOTS.filter(name => files.has(`${name}.jpg`) || files.has(`${name}.png`)).map(name => <li key={name}>
      {files.has(`${name}.jpg`) ? <img src={`${base}${name}.jpg`} alt={`${STUDIO_LABELS[name]} view of ${job.product_id}`} loading="lazy" width={160} height={160} /> : null}
      <span>{STUDIO_LABELS[name]}</span>
      {files.has(`${name}.jpg`) ? <a href={`${base}${name}.jpg?download`}>White background (JPEG)</a> : null}
      {files.has(`${name}.png`) ? <a href={`${base}${name}.png?download`}>Transparent (PNG)</a> : null}
    </li>)}</ul>
    {files.has("turntable.mp4") ? <p><a href={`${base}turntable.mp4?download`}>Turntable video (MP4)</a></p> : null}
  </div>;
}

function TextField({ label, name }: { label: string; name: string }) {
  return <label>{label}<input name={name} required maxLength={64} pattern="[A-Za-z0-9][A-Za-z0-9_.-]*" /></label>;
}

export function ThreeDAdminScreen({ jobs, enabled, fewPhotos = false, error, notice, jobId, action }: Props) {
  const drafts = jobs.filter(job => job.status === "draft");
  return <div className="three-admin">
    <p className="kicker">Rig · Administration</p>
    <h1>3D product views</h1>
    <p>Check each product before shoppers see it. Only approved products and parts that fit can appear together.</p>
    <p><a href="/billing">View billing</a> · <a href="/rig/admin/three-d/">Refresh progress</a> · <a href="/rig/admin/three-d/capture/">Photograph a product</a></p>
    {notice && NOTICES[notice] ? <p role="status" className="three-notice">{NOTICES[notice]}</p> : null}
    {error ? <p role="alert" className="three-notice">{error}</p> : null}
    {!enabled ? <section><h2>3D is not available for this organisation</h2><p>Check your add-on in billing.</p></section> : <>
      <section>
        <h2 id="prepare-product">Prepare a product</h2>
        <p>The easiest way is to <a href="/rig/admin/three-d/capture/">photograph the product with the capture guide</a>, which uploads the photos and fills this form for you. Or use photos already uploaded to your shop. Enter one file name per line, including its extension. Each photo must be a JPEG or PNG, at most 20 MB. A job can contain up to 70 photos and 1 GB in total.</p>
        <form action={action}>
          <input type="hidden" name="operation" value="submit" /><input type="hidden" name="jobId" value={jobId} />
          <TextField label="Product code" name="product" />
          <label>Starting files<select name="source" defaultValue="scan">
            {fewPhotos ? <option value="ai">One to four photos (.jpg or .png)</option> : null}
            <option value="scan">50 to 70 overlapping photos (.jpg or .png)</option>
          </select></label>
          <label>Uploaded file names<textarea name="files" required rows={3} maxLength={21000} /></label>
          <div className="three-fields">{[["Width", "width"], ["Height", "height"], ["Depth", "depth"]].map(([label, name]) =>
            <label key={name}>{label} (mm)<input name={name} type="number" min="0.01" max="100000" step="0.01" required /></label>)}</div>
          <label>Measured attachment points<textarea name="anchors" required rows={3} maxLength={8000} aria-describedby="three-points-help" /></label>
          <p id="three-points-help">One point per line: name, X, Y, Z in millimetres, then four rotation values (X, Y, Z, W). Use 0, 0, 0, 1 for no rotation. Position is measured from the product file’s origin.</p>
          <label>Maximum preparation cost (USD)<input name="limit" type="number" min="0" max="100" step="0.01" defaultValue="0" required /></label>
          <button type="submit">Prepare product view</button>
        </form>
      </section>
      <section><h2>Products to review</h2>
        {!drafts.length ? <div><b>0</b><p>No products are waiting for approval.</p><p><a href="#prepare-product">Prepare product view</a></p></div> : drafts.map(job => <article key={job.id} id={"model-"+job.id}>
          <h3>{job.product_id}</h3>
          {job.capture_provenance&&<section aria-label="Capture provenance"><h4>Capture provenance</h4>
            <p>{job.capture_provenance.evidence_kind==='deterministic-fixture'?'Deterministic fixture — real reconstruction is unverified.':job.capture_provenance.evidence_kind==='brain-photogrammetry'?'Forge photogrammetry result — model review required.':'Local CPU preparation result.'}</p>
            <p>Capture <code>{job.capture_provenance.capture_id}</code>, handoff version {job.capture_provenance.handoff_version}, photo revision {job.capture_provenance.source_revision}.</p>
            <p>Handoff SHA-256: <code>{job.capture_provenance.manifest_sha256}</code></p>
            <a href={'/rig/admin/three-d/capture?capture='+job.capture_provenance.capture_id}>Open source capture</a>
          </section>}
          <p>Dimensions: {job.report?.dimensions_mm.join(" × ")} mm</p>
          <p>Attachment points: {Object.keys(job.report?.anchors ?? {}).join(", ")}</p>
          <ProductPreview id={job.id} anchors={job.report?.anchors ?? {}} />
          <StudioMedia job={job} />
          <form action={action}>
            <input type="hidden" name="operation" value="approve" /><input type="hidden" name="id" value={job.id} />
            {job.capture_provenance && <input type="hidden" name="model_sha256" value={job.report?.sha256 ?? ""} />}
            <label className="three-check"><input type="checkbox" name="scale" required />I checked the real dimensions.</label>
            <label className="three-check"><input type="checkbox" name="appearance" required />I checked the appearance from every side.</label>
            <label className="three-check"><input type="checkbox" name="attachment_points" required />I checked the attachment points.</label>
            <button type="submit">Approve product view</button>
          </form>
        </article>)}
      </section>
      <section><h2>Preparation progress</h2>{!jobs.length ? <div><b>0</b><p>No products have been submitted.</p><p><a href="#prepare-product">Prepare product view</a></p></div> : <ul>{jobs.map(job =>
        <li key={job.id}><strong>{job.product_id}</strong> — {LABELS[job.status] ?? "Check progress"}
          {job.status === "failed" ? <p>The product did not pass preparation. Check the files and dimensions before trying again.</p> : null}
        </li>)}</ul>}</section>
      <section><h2>Product images and video</h2>
        <p>Every prepared product comes with studio photos from four angles and a turntable video, ready for your product pages, marketplaces and social posts.</p>
        {jobs.filter(job => job.status === "approved" && job.report?.studio?.length).length
          ? jobs.filter(job => job.status === "approved" && job.report?.studio?.length).map(job => <article key={job.id}><h3>{job.product_id}</h3><StudioMedia job={job} /></article>)
          : <p>Approved products with images will appear here.</p>}
      </section>
      {jobs.some(job => job.status === "approved" && Array.isArray(job.info_points)) && <section>
        <h2>Model info points</h2>
        {jobs.filter(job => job.status === "approved" && Array.isArray(job.info_points)).map(job =>
          <article key={job.id}><h3>{job.product_id}</h3>
            <InfoPointEditor key={job.id + (job.report?.sha256 ?? "")} id={job.id} saved={job.info_points!} modelSha256={job.report?.sha256} />
          </article>)}
      </section>}
      <section><h2>Finishes</h2>
        <p>Let shoppers switch the product between finishes in the 3D view, for example coating colours. One finish per line: name, colour as #RRGGBB, metal look from 0 to 1, roughness from 0 to 1. To recolour only some parts, add their material names after a comma, separated by semicolons.</p>
        <p>Example: <code>OD Green, #4B5320, 0.1, 0.6</code></p>
        <form action={action}><input type="hidden" name="operation" value="finishes" />
          <TextField label="Product code" name="product" />
          <label>Finishes<textarea name="finishes" rows={4} maxLength={4000} aria-describedby="three-finish-help" /></label>
          <p id="three-finish-help">Leave the list empty and save to remove all finishes from this product.</p>
          <button type="submit">Save finishes</button>
        </form>
      </section>
      <section><h2>Attach an approved part</h2><p>The part must already have an approved fit to this product or its family. Use the named points from the approved product views.</p>
        <form action={action}><input type="hidden" name="operation" value="mounts" />
          <TextField label="Centre product code" name="centre" /><TextField label="Part code" name="part" />
          <TextField label="Point on the centre product" name="centre_anchor" /><TextField label="Point on the part" name="part_anchor" />
          <button type="submit">Save attachment points</button>
        </form>
      </section>
      <section><h2>Reset a showroom terminal</h2><p>This clears the current selection and contact details when the terminal is connected.</p>
        <form action={action}><input type="hidden" name="operation" value="reset" />
          <label>Terminal ID<input name="id" required pattern="[0-9a-fA-F-]{36}" maxLength={36} /></label>
          <button type="submit">Reset terminal</button>
        </form>
      </section>
    </>}
  </div>;
}
