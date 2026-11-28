import { makeTankFetch, type TankActor, type TankSettings } from "../edge/tank-transport";
import { edgeContext, fetchWithDeadline } from "./request";

export function sessionTransport(actor: TankActor | null) {
  const context = edgeContext();
  if (context?.ctx.workspaceEdge) return makeTankFetch(context.env as TankSettings, actor);
  return makeTankFetch({
    TANK_URL: process.env.TANK_URL ?? "http://tank:8000",
    TANK_URL_US: process.env.TANK_URL_US, TANK_URL_ZA: process.env.TANK_URL_ZA,
    TANK_ACCESS_CLIENT_ID: process.env.TANK_ACCESS_CLIENT_ID,
    TANK_ACCESS_CLIENT_SECRET: process.env.TANK_ACCESS_CLIENT_SECRET,
    TANK_WORKSPACE_ASSERTION_KEY: process.env.TANK_WORKSPACE_ASSERTION_KEY,
  }, actor, true);
}

export function serviceFetch(input: RequestInfo | URL, init: RequestInit = {}) {
  return fetchWithDeadline(input, init, sessionTransport(null));
}
