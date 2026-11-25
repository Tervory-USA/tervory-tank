import { RecordIcon, RecordPage } from "../record-page";
import { RECORDS_PAGE, RECORD_TYPE, reportPage, type RadixRecord, type RadixReport } from "./records-model";

const TYPE_ICON = { scan: "/radix/monitor.svg", report: "/radix/file-text.svg" } as const;
const PRIVATE = "/radix/lock-keyhole.svg";

function Field({ label, value, className }: { label: string; value: string | null; className?: string }) {
  return (
    <div className={className}>
      <p className="rp-label">{label}</p>
      <p className="rp-value">{value}</p>
    </div>
  );
}

function RecordRow({ row }: { row: RadixRecord }) {
  return (
    <a className="rp-record" href={reportPage(row.scanId)} data-record-kind={row.kind}>
      <span className="rp-icon-box"><RecordIcon src={TYPE_ICON[row.kind]} /></span>
      <div className="rp-record-name">
        <h2 className="rp-record-type">{RECORD_TYPE[row.kind]}</h2>
        <p className="rp-record-status">Completed</p>
      </div>
      <Field className="rp-record-field rp-record-target" label="Target" value={row.target} />
      <Field className="rp-record-field rp-record-done" label="Completed" value={row.completed} />
      <span className="rp-record-open">
        <RecordIcon src={PRIVATE} />
        <span className="rp-button">Result</span>
      </span>
    </a>
  );
}

/** Radix findings and reports (Figma 752:45 at 1440, 752:147 at 375): the client's own completed records. */
export function RadixRecords({ rows }: { rows: RadixRecord[] }) {
  return (
    <RecordPage home="/radix" label="Radix">
      <p className="rp-product">Radix</p>
      <h1 className="rp-title">Findings and Reports</h1>
      <section className="rp-records" aria-label="Scans">
        <div className="rp-records-head"><span>Scans</span><span>Target</span><span>Completed</span></div>
        {rows.map((row) => <RecordRow key={`${row.kind}:${row.scanId}`} row={row} />)}
      </section>
    </RecordPage>
  );
}

/** Private report view (Figma 752:76 / 752:179 from a scan, 752:121 / 752:224 from a report). */
export function RadixReportView({ report }: { report: RadixReport }) {
  return (
    <RecordPage home="/radix" label="Radix" className="rp-report">
      <a className="rp-button rp-back" href={RECORDS_PAGE}>Findings and Reports</a>
      <h1 className="rp-title">{RECORD_TYPE[report.kind]}</h1>
      <p className="rp-private"><RecordIcon src={PRIVATE} /><span>{report.complete ? "Completed" : null}</span></p>
      <article className="rp-sheet">
        <div className="rp-sheet-facts">
          <Field label="Scan ID" value={report.scanId} />
          <Field label="Target" value={report.target} />
          <Field className="rp-wide" label="Completed" value={report.completed} />
        </div>
        <section className="rp-sheet-findings">
          <h2>Findings</h2>
          {report.findings.map((finding, ordinal) => (
            <div className="rp-finding" key={ordinal}>
              <div>
                <p className="rp-label">Finding</p>
                <p className="rp-value"><a href={finding.evidence}>{finding.title}</a></p>
              </div>
              <Field label="Severity" value={finding.severity} />
              <Field className="rp-wide rp-explanation" label="Explanation" value={finding.explanation} />
              <Field className="rp-wide rp-remediation" label="Remediation" value={finding.remediation} />
            </div>
          ))}
        </section>
      </article>
    </RecordPage>
  );
}
