"use client";

// "Dealer no-reply time: [hours] hours  Change" (frame 770:739, node 776:898). Change turns the
// hours into a number field in place; Enter saves through Tank. No other words are added.
import { useState } from "react";
import { NO_REPLY_HOURS, WORDS } from "./model";

export function NoReplySetting({ hours, action }: { hours: number; action: (form: FormData) => void | Promise<void> }) {
  const [editing, setEditing] = useState(false);
  const [before, after] = WORDS.noReplySetting(hours).split(String(hours));
  return (
    <form className="zz-setting" action={async form => { await action(form); setEditing(false); }}>
      {editing ? (
        <span className="zz-setting-text">
          {before}
          <input className="zz-hours" name="hours" type="number" inputMode="numeric" required autoFocus
            min={NO_REPLY_HOURS.min} max={NO_REPLY_HOURS.max} step={1} defaultValue={hours}
            aria-label={WORDS.noReplySetting(hours)} />
          {after}
        </span>
      ) : (
        <>
          <span className="zz-setting-text">{WORDS.noReplySetting(hours)}</span>
          <button type="button" className="zz-change" onClick={() => setEditing(true)}>{WORDS.change}</button>
        </>
      )}
    </form>
  );
}
