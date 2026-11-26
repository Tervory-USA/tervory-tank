import { edgeContext, noteUnavailable } from "../edge/runtime";
import { lastSeenId, lastSeenJson, unavailableCss, unavailableMarkup, type LastSeen, type UnavailableScreen } from "../edge/unavailable";

/** Workers only: this user's own last view, read back by the Worker if Tank is unavailable. */
export function LastSeenData({ data }: { data: LastSeen }) {
  if (!edgeContext()) return null;
  return <script type="application/json" id={lastSeenId} dangerouslySetInnerHTML={{ __html: lastSeenJson(data) }} />;
}

/** The approved unavailable state (same markup as the Worker's own document). */
export function UnavailableState({ screen }: { screen: UnavailableScreen }) {
  // Only rendered after a Tank read failed: never keep it as the user's last view.
  noteUnavailable();
  return <><style dangerouslySetInnerHTML={{ __html: unavailableCss }} /><div dangerouslySetInnerHTML={{ __html: unavailableMarkup(screen, null) }} /></>;
}
