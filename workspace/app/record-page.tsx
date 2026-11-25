import type { ReactNode } from "react";

/** Header of the approved light record pages; the logo is the on-white file, used as-is. */
export function RecordPage({ home, label, children, className }: { home: string; label: string; children: ReactNode; className?: string }) {
  return (
    <div className="rp">
      <header className="rp-header">
        <a href={home} aria-label={label}>
          <img src="/brand/tervory-logo-on-white.png" alt="Tervory" width={144} height={26.4} decoding="async" />
        </a>
      </header>
      <div className={className ? `rp-main ${className}` : "rp-main"}>{children}</div>
    </div>
  );
}

/** A 24px icon downloaded from the approved frame. */
export function RecordIcon({ src }: { src: string }) {
  return <img className="rp-icon" src={src} alt="" width={24} height={24} />;
}
