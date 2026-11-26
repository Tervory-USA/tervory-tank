// No backend in this checkout atomically persists Idempotency-Key with these
// actions. Queue delivery therefore records waiting work; it never executes it.
// Backend follow-up: claim the key in the action's database transaction and
// return the stored result for repeats, including after an uncertain response.
export const replayContracts = [
  { method: "POST", path: /^\/chats\/api\/threads$/, action: "Create chat", upstream: "/v1/command/threads", source: "vendor/tervory-tank/tank/command.py:384", automatic: false },
  { method: "PATCH", path: /^\/chats\/api\/threads\/[\w-]+$/, action: "Rename chat", upstream: "/v1/command/threads/{thread}", source: "vendor/tervory-tank/tank/command.py:458", automatic: false },
  { method: "POST", path: /^\/chats\/api\/threads\/[\w-]+\/turn$/, action: "Chat turn", upstream: "/v1/command/threads/{thread}/turn", source: "vendor/tervory-tank/tank/command.py:685", automatic: false },
  { method: "POST", path: /^\/chats\/api\/threads\/[\w-]+\/attachments$/, action: "Chat upload", upstream: "/v1/command/threads/{thread}/attachments", source: "vendor/tervory-tank/tank/command.py:2125", automatic: false },
  { method: "POST", path: /^\/chats\/api\/cards\/[\w-]+$/, action: "Confirm or cancel work, including paid steps", upstream: "/v1/command/cards/{card}", source: "vendor/tervory-tank/tank/command.py:767", automatic: false },
  { method: "POST", path: /^\/api\/base$/, action: "Upload business data or retry a batch", upstream: "/v1/base/run; /v1/base/rerun; /v1/base/retry", source: "workspace/app/api/base/route.ts:28", automatic: false },
  { method: "POST", path: /^\/api\/tasks$/, action: "Propose task; existing explicit Confirm and gates 7 and 8 remain unchanged", upstream: "/v1/command/threads; /v1/command/threads/{thread}/actions", source: "workspace/lib/workspace-gates.ts:147", automatic: false },
  { method: "POST", path: /^\/api\/chat$/, action: "Workspace chat through the existing gates", upstream: "/v1/command/threads/{thread}/turn", source: "workspace/app/api/chat/route.ts:10", automatic: false },
  { method: "POST", path: /^\/market-lab\/ask$/, action: "Ask Market Lab using stored sources", upstream: "/v1/market-lab/ask", source: "workspace/app/market-lab/ask/route.ts:5", automatic: false },
  { method: "POST", path: /^\/market-lab\/files$/, action: "Upload Market Lab source files", upstream: "/v1/vaults/lab.vault/files", source: "workspace/app/market-lab/files/route.ts:6", automatic: false },
  { method: "POST", path: /^\/market-lab\/warnings\/feedback$/, action: "Record Market Lab warning feedback", upstream: "/v1/market-lab/warnings/feedback", source: "workspace/app/market-lab/warnings/feedback/route.ts:5", automatic: false },
  { method: "PUT", path: /^\/settings\/paid-steps\/api$/, action: "Change paid-step policy", upstream: "/v1/command/paid-steps/{step}", source: "workspace/app/settings/paid-steps/api/route.ts:9", automatic: false },
  { method: "POST", path: /^\/api\/edge\/actions\/trigger\/propose$/, action: "Propose Trigger work for explicit confirmation", upstream: "/v1/command/trigger/console/propose", source: "workspace/app/trigger/actions.ts:89", automatic: false },
  { method: "POST", path: /^\/api\/edge\/actions\/trigger\/confirm$/, action: "Confirm or cancel Trigger work, including paid steps", upstream: "/v1/command/cards/{card}", source: "workspace/app/trigger/actions.ts:100", automatic: false },
  { method: "POST", path: /^\/api\/edge\/actions\/vaults\/(?:base|lab|tiger|zenas)\/files$/, action: "Upload product source files (Base, Market Lab, Tiger, Zenas)", upstream: "/v1/vaults/{base.vault|lab.vault|tiger.vault|zenas.vault}/files", source: "workspace/lib/tank.ts:943", automatic: false },
] as const;

export function waitingContract(method: string, pathname: string) {
  return replayContracts.find(row => row.method === method && row.path.test(pathname));
}

// Approved Figma unavailable states (page "15 · Proposed states", 24 Nov):
// edge/unavailable.ts. No screen here still needs a Figma frame.
export const coldStartScreens = ["/", "/control", "/admin/unpriced"] as const;
export const coldStartMessage = "Your workspace is unavailable. Please try again.";
export const unpricedColdStartMessage = "The console could not be loaded. Please try again.";
