# Workspace design register

**Status: Approved 3 Nov 2026, 17:40 PT** (Claude, under the founder's 3 Nov 13:28 delegation to approve the basics): the 16 Results and Task board frames and their wording, at this commit. Feedback and Paid steps settings were drawn in `bd800c2d`; they remain Proposed, not approved. See the Wave 5 frame table below.

Branch: `codex/figma-workspace`, created from `origin/main` at `8857cd3e`. File: [Workspace proposals](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=514-3092).

Scope: C4 results; C3 task board; C6 result feedback; founder paid-step settings. Completed: Results and Task board, each with desktop 1440×900 and mobile 375×900 default, empty, loading and error views. Feedback and Paid steps settings are drawn with the states and evidence listed in the Wave 5 continuation below. Long content scrolls vertically; screenshots show the initial viewport.

## Rules and reuse

White CRM menu and surfaces, light canvas, navy primary actions, Inter throughout new instances, 8px corners, 8/16/24 spacing. Existing shared menu, mobile bar, CRM fields and action instances are preserved. No pre-existing master or screen is edited; overrides affect new menu instances only. Proposed composite components reuse these instances and the existing colour/spacing/radius variables. Input border #848da3 has 3.32:1 contrast on white.

Sources: `workspace/app/control/view.tsx` (seven Squad products), `workspace/app/market-lab/warnings.tsx` (Useful / Not useful), `workspace/app/skala/gold/view.tsx` (Wrong), `workspace/app/control/widgets.tsx` (Pause all paid work / Resume paid work), `workspace/lib/admin.ts` (dynamic ladder steps), existing Figma CRM/Marketing components and client dashboard. User-requested labels remain Proposed until founder review.

## Download data and behaviour

All result data are Proposed design fixtures, not live client results. Each Download action opens its matching fixture under `fixtures/` on this branch. GitHub access may be required. Production must bind each result to its authorized artifact download URL. Eight sample products: Base, Tiger, Market Lab, Rig, Tisan, Radix, Zenas and Trigger. The list is data-driven, not a limit on future products. Empty and loading views never present fabricated downloadable results.

The register records authored prototype actions; it does not claim browser gesture or backend tests. No runtime code, paid provider, credential, ladder routing or access-control policy is changed.

## Frames and screenshots

| Screen / device / state | Status | Node ID | Screenshot |
|---|---|---|---|
| Results / Desktop / Default · Proposed | Proposed | [514:3163](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=514-3163) | [results-desktop-default.png](evidence/results-desktop-default.png) |
| Results / Desktop / Empty · Proposed | Proposed | [514:3441](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=514-3441) | [results-desktop-empty.png](evidence/results-desktop-empty.png) |
| Results / Desktop / Loading · Proposed | Proposed | [514:3560](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=514-3560) | [results-desktop-loading.png](evidence/results-desktop-loading.png) |
| Results / Desktop / Error · Proposed | Proposed | [514:3681](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=514-3681) | [results-desktop-error.png](evidence/results-desktop-error.png) |
| Results / Mobile / Default · Proposed | Proposed | [514:3802](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=514-3802) | [results-mobile-default.png](evidence/results-mobile-default.png) |
| Results / Mobile / Empty · Proposed | Proposed | [514:3983](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=514-3983) | [results-mobile-empty.png](evidence/results-mobile-empty.png) |
| Results / Mobile / Loading · Proposed | Proposed | [514:4001](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=514-4001) | [results-mobile-loading.png](evidence/results-mobile-loading.png) |
| Results / Mobile / Error · Proposed | Proposed | [514:4021](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=514-4021) | [results-mobile-error.png](evidence/results-mobile-error.png) |
| Tasks / Desktop / Default · Proposed | Proposed | [514:17565](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=514-17565) | [tasks-desktop-default.png](evidence/tasks-desktop-default.png) |
| Tasks / Desktop / Empty · Proposed | Proposed | [514:17723](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=514-17723) | [tasks-desktop-empty.png](evidence/tasks-desktop-empty.png) |
| Tasks / Desktop / Loading · Proposed | Proposed | [514:17842](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=514-17842) | [tasks-desktop-loading.png](evidence/tasks-desktop-loading.png) |
| Tasks / Desktop / Error · Proposed | Proposed | [514:17963](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=514-17963) | [tasks-desktop-error.png](evidence/tasks-desktop-error.png) |
| Tasks / Mobile / Default · Proposed | Proposed | [514:18084](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=514-18084) | [tasks-mobile-default.png](evidence/tasks-mobile-default.png) |
| Tasks / Mobile / Empty · Proposed | Proposed | [514:18141](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=514-18141) | [tasks-mobile-empty.png](evidence/tasks-mobile-empty.png) |
| Tasks / Mobile / Loading · Proposed | Proposed | [514:18159](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=514-18159) | [tasks-mobile-loading.png](evidence/tasks-mobile-loading.png) |
| Tasks / Mobile / Error · Proposed | Proposed | [514:18179](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=514-18179) | [tasks-mobile-error.png](evidence/tasks-mobile-error.png) |

## Wording inventory

Every visible string is listed below. **Proposed** is the conservative approval status even for reused product words; provenance above distinguishes reuse. Each screen carries a visible Proposed label. Data examples are also Proposed. This prevents any new string from being mistaken for approved wording.

| Wording | Status |
|---|---|
| Account settings | Proposed |
| Add a note | Proposed |
| All files | Proposed |
| All products | Proposed |
| Base | Proposed |
| Base · Table | Proposed |
| Billing | Proposed |
| Business | Proposed |
| CRM | Proposed |
| Calendar | Proposed |
| Cases | Proposed |
| Channels | Proposed |
| Chat bot | Proposed |
| Clients | Proposed |
| Competitor prices | Proposed |
| Composer | Proposed |
| Contacts | Proposed |
| Delaware dealer list | Proposed |
| Delivered | Proposed |
| Documents, tables, alerts and files | Proposed |
| Download | Proposed |
| Failed | Proposed |
| Feedback | Proposed |
| Google posts | Proposed |
| Google reviews | Proposed |
| Inbox | Proposed |
| Invoices | Proposed |
| Leads | Proposed |
| Lease review | Proposed |
| Loading… | Proposed |
| Market Lab | Proposed |
| Market Lab · Document | Proposed |
| Market research | Proposed |
| Marketing | Proposed |
| No work yet | Proposed |
| Not useful | Proposed |
| Open | Proposed |
| Opportunities | Proposed |
| Proposed | Proposed |
| Queued | Proposed |
| Queued · Running · Delivered · Unverified · Failed | Proposed |
| Quote draft | Proposed |
| Quotes | Proposed |
| Radix · Document | Proposed |
| Receipts | Proposed |
| Report | Proposed |
| Results | Proposed |
| Rig | Proposed |
| Rig · File | Proposed |
| Running | Proposed |
| Sales | Proposed |
| Settings | Proposed |
| Something went wrong | Proposed |
| Task board | Proposed |
| Tasks | Proposed |
| Tiger | Proposed |
| Tiger · Alert | Proposed |
| Tisan | Proposed |
| Tisan · File | Proposed |
| Trigger · Table | Proposed |
| Try again | Proposed |
| Unverified | Proposed |
| Useful | Proposed |
| Voice | Proposed |
| Workspace | Proposed |
| Write | Proposed |
| Writing | Proposed |
| Wrong | Proposed |
| Zenas · Document | Proposed |
| ⌄ | Proposed |
| ☰ | Proposed |

## Node ledger

All created nodes, instance descendants and subsequently changed IDs are listed in the JSON evidence. Reused source masters are references, not changed IDs. Failed rolled-back writes are excluded.

| Screen | Full node and prototype-action ledger |
|---|---|
| Results | [IDs and actions](evidence/results.json) (761 IDs) |
| Tasks | [IDs and actions](evidence/tasks.json) (533 IDs) |

## Review limitations

Results and Task board retain their recorded approval. Feedback and Paid steps remain Proposed. Prototype fixtures are review data. Founder-only settings need existing server-side founder authorization when implemented. Ask/Auto is a new founder-requested design proposal; it does not override today’s automatic runtime ladder. Each paid step returned by each task ladder gets its own control; the illustrated categories are not an asserted live provider inventory.

## Quota stop resolved

The earlier quota stop is superseded by `bd800c2d`, which created the Feedback and Paid steps frames and their desktop/mobile state evidence listed below. Results `f1e463c2` and Task board `0458cc63` retain their approval above; Feedback and Paid steps remain Proposed.

## Wave 5 continuation — Proposed, 4 Nov 2026

C6 feedback with an optional note and founder paid-step settings are now drawn. These additions remain Proposed; the existing Results/Tasks approval above does not approve them. [Figma page](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=514-3092).

Feedback preserves the product, result title and matching fixture download in every context. Results Open/Add a note enters the matching product and width. Save feedback opens its matching acknowledgement; this is a prototype, not persisted feedback. None/Useful/Not useful/Wrong use the existing component variants. Notes are optional. All eight products have Note and Saved views at both widths, plus shared empty/loading/error states.

Paid settings show one independent Ask/Auto pair per paid step, grouped by task, and a separate global pause/resume. Free steps stay automatic. Paused styling keeps each stored mode; illustrative Task A/B and paid-step/route placeholders do not claim a live provider inventory. Production implementation must bind stable task/step identities and policy state; current admin step records and global pause alone do not provide that contract. No runtime policy changes are made.

All new wording/data, including optional-note example, acknowledgements, pause explanations and bracketed settings placeholders, are **Proposed**. The exhaustive [copy inventory](evidence/w5/copy-proposed.json) marks every visible string conservatively Proposed for these new screens. [Frame IDs, dimensions and SHA-256 hashes](evidence/w5/frames.json); creation receipts include every surviving created descendant ID; [existing prototype nodes changed](evidence/w5/prototype-links.json) and [component choice nodes changed](evidence/w5/component-links.json). No existing frame IDs were replaced.

Light surfaces, Inter and navy primary controls are reused from the existing CRM components. Every creation receipt records font/bounds checks; no text overflow or non-Inter text was found. Desktop/mobile feedback and paid default screenshots were visually inspected. The settings examples contain five pairs across two tasks at each width, rather than one pair per model/provider.

| Screen / context / state | Width | Frame ID | Screenshot |
| --- | --- | --- | --- |
| Feedback · Base · Note · Proposed | 1440 | [556:3054](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=556-3054) | [PNG](evidence/w5/feedback-base-note-1440.png) |
| Feedback · Base · Saved · Proposed | 1440 | [556:3190](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=556-3190) | [PNG](evidence/w5/feedback-base-saved-1440.png) |
| Feedback · Tiger · Note · Proposed | 1440 | [556:3319](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=556-3319) | [PNG](evidence/w5/feedback-tiger-note-1440.png) |
| Feedback · Tiger · Saved · Proposed | 1440 | [556:3455](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=556-3455) | [PNG](evidence/w5/feedback-tiger-saved-1440.png) |
| Feedback · Market Lab · Note · Proposed | 1440 | [557:5147](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-5147) | [PNG](evidence/w5/feedback-market-lab-note-1440.png) |
| Feedback · Market Lab · Saved · Proposed | 1440 | [557:5283](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-5283) | [PNG](evidence/w5/feedback-market-lab-saved-1440.png) |
| Feedback · Rig · Note · Proposed | 1440 | [557:5412](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-5412) | [PNG](evidence/w5/feedback-rig-note-1440.png) |
| Feedback · Rig · Saved · Proposed | 1440 | [557:5548](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-5548) | [PNG](evidence/w5/feedback-rig-saved-1440.png) |
| Feedback · Tisan · Note · Proposed | 1440 | [557:5679](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-5679) | [PNG](evidence/w5/feedback-tisan-note-1440.png) |
| Feedback · Tisan · Saved · Proposed | 1440 | [557:5815](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-5815) | [PNG](evidence/w5/feedback-tisan-saved-1440.png) |
| Feedback · Radix · Note · Proposed | 1440 | [557:5944](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-5944) | [PNG](evidence/w5/feedback-radix-note-1440.png) |
| Feedback · Radix · Saved · Proposed | 1440 | [557:6080](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-6080) | [PNG](evidence/w5/feedback-radix-saved-1440.png) |
| Feedback · Zenas · Note · Proposed | 1440 | [557:6417](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-6417) | [PNG](evidence/w5/feedback-zenas-note-1440.png) |
| Feedback · Zenas · Saved · Proposed | 1440 | [557:6553](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-6553) | [PNG](evidence/w5/feedback-zenas-saved-1440.png) |
| Feedback · Trigger · Note · Proposed | 1440 | [557:6682](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-6682) | [PNG](evidence/w5/feedback-trigger-note-1440.png) |
| Feedback · Trigger · Saved · Proposed | 1440 | [557:6818](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-6818) | [PNG](evidence/w5/feedback-trigger-saved-1440.png) |
| Feedback · Result · Empty · Proposed | 1440 | [557:7633](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-7633) | [PNG](evidence/w5/feedback-result-empty-1440.png) |
| Feedback · Result · Loading · Proposed | 1440 | [557:7753](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-7753) | [PNG](evidence/w5/feedback-result-loading-1440.png) |
| Feedback · Result · Error · Proposed | 1440 | [557:7875](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-7875) | [PNG](evidence/w5/feedback-result-error-1440.png) |
| Feedback · Base · Note · Proposed | 375 | [557:4919](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-4919) | [PNG](evidence/w5/feedback-base-note-375.png) |
| Feedback · Base · Saved · Proposed | 375 | [557:4979](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-4979) | [PNG](evidence/w5/feedback-base-saved-375.png) |
| Feedback · Tiger · Note · Proposed | 375 | [557:5032](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-5032) | [PNG](evidence/w5/feedback-tiger-note-375.png) |
| Feedback · Tiger · Saved · Proposed | 375 | [557:5092](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-5092) | [PNG](evidence/w5/feedback-tiger-saved-375.png) |
| Feedback · Market Lab · Note · Proposed | 375 | [557:6949](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-6949) | [PNG](evidence/w5/feedback-market-lab-note-375.png) |
| Feedback · Market Lab · Saved · Proposed | 375 | [557:7009](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-7009) | [PNG](evidence/w5/feedback-market-lab-saved-375.png) |
| Feedback · Rig · Note · Proposed | 375 | [557:7062](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-7062) | [PNG](evidence/w5/feedback-rig-note-375.png) |
| Feedback · Rig · Saved · Proposed | 375 | [557:7122](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-7122) | [PNG](evidence/w5/feedback-rig-saved-375.png) |
| Feedback · Tisan · Note · Proposed | 375 | [557:7177](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-7177) | [PNG](evidence/w5/feedback-tisan-note-375.png) |
| Feedback · Tisan · Saved · Proposed | 375 | [557:7237](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-7237) | [PNG](evidence/w5/feedback-tisan-saved-375.png) |
| Feedback · Radix · Note · Proposed | 375 | [557:7290](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-7290) | [PNG](evidence/w5/feedback-radix-note-375.png) |
| Feedback · Radix · Saved · Proposed | 375 | [557:7350](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-7350) | [PNG](evidence/w5/feedback-radix-saved-375.png) |
| Feedback · Zenas · Note · Proposed | 375 | [557:7405](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-7405) | [PNG](evidence/w5/feedback-zenas-note-375.png) |
| Feedback · Zenas · Saved · Proposed | 375 | [557:7465](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-7465) | [PNG](evidence/w5/feedback-zenas-saved-375.png) |
| Feedback · Trigger · Note · Proposed | 375 | [557:7518](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-7518) | [PNG](evidence/w5/feedback-trigger-note-375.png) |
| Feedback · Trigger · Saved · Proposed | 375 | [557:7578](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-7578) | [PNG](evidence/w5/feedback-trigger-saved-375.png) |
| Feedback · Result · Empty · Proposed | 375 | [557:7996](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-7996) | [PNG](evidence/w5/feedback-result-empty-375.png) |
| Feedback · Result · Loading · Proposed | 375 | [557:8040](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-8040) | [PNG](evidence/w5/feedback-result-loading-375.png) |
| Feedback · Result · Error · Proposed | 375 | [557:8086](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=557-8086) | [PNG](evidence/w5/feedback-result-error-375.png) |
| Paid steps · Default · Proposed | 1440 | [559:3085](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=559-3085) | [PNG](evidence/w5/paid-steps-default-1440.png) |
| Paid steps · Paused · Proposed | 1440 | [559:3249](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=559-3249) | [PNG](evidence/w5/paid-steps-paused-1440.png) |
| Paid steps · Saved · Proposed | 1440 | [559:3414](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=559-3414) | [PNG](evidence/w5/paid-steps-saved-1440.png) |
| Paid steps · Empty · Proposed | 1440 | [562:3565](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=562-3565) | [PNG](evidence/w5/paid-steps-empty-1440.png) |
| Paid steps · Loading · Proposed | 1440 | [562:3679](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=562-3679) | [PNG](evidence/w5/paid-steps-loading-1440.png) |
| Paid steps · Error · Proposed | 1440 | [562:3795](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=562-3795) | [PNG](evidence/w5/paid-steps-error-1440.png) |
| Paid steps · Default · Proposed | 375 | [561:3445](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=561-3445) | [PNG](evidence/w5/paid-steps-default-375.png) |
| Paid steps · Paused · Proposed | 375 | [561:3533](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=561-3533) | [PNG](evidence/w5/paid-steps-paused-375.png) |
| Paid steps · Saved · Proposed | 375 | [561:3622](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=561-3622) | [PNG](evidence/w5/paid-steps-saved-375.png) |
| Paid steps · Empty · Proposed | 375 | [562:3910](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=562-3910) | [PNG](evidence/w5/paid-steps-empty-375.png) |
| Paid steps · Loading · Proposed | 375 | [562:3948](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=562-3948) | [PNG](evidence/w5/paid-steps-loading-375.png) |
| Paid steps · Error · Proposed | 375 | [562:3988](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=562-3988) | [PNG](evidence/w5/paid-steps-error-375.png) |

### Wave 5 validation and publishing

Continued on `codex/figma-w5`, PR #685, under the founder’s 4 Nov 06:47 instruction. The preceding quota-stop section is historical. C6 and paid-step additions now comprise 50 Proposed frames: 38 per-result feedback/note/acknowledgement/state views and 12 paid-settings views. Existing Results/Tasks approvals are preserved; no new approval is inferred. [Final canvas read-back](evidence/w5/final-readback.json) confirms exact dimensions, Inter throughout, note/save controls and exactly one Ask/Auto pair for each of five example paid steps in each populated settings frame. All 50 PNG dimensions and SHA-256 values match frames.json. Examples use task/step placeholders rather than inventing configured providers. No runtime ladder, paid routing, persistence or founder authorization changed.

## Page 27 · Import and export — Proposed 26 Nov 2026

**Status: Proposed, not approved.** Every word on this page is proposed wording for the founder to approve. Requested by the founder on 26 Nov (11:19 PT): Trigger needs import and export for contacts, products and more, and so do the other products, so one shared import and export flow serves every product. Design only: no code, runtime, routing or policy changed.

Figma page: [27 · Import and export](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=827-26800) (page node **827:26800**). Branch `claude/figma-import-export`. Registered here, next to page 26 (PR #926, same register), because page 27 reuses page 26's components.

**Frame count: 59 top-level frames** = 28 screens × 2 widths (1440 and 375, all labelled “Proposed 26 Nov”) + 1 components frame + 1 wording table + 1 page header (**834:5142**, [screenshot](evidence/p27/page-header.png)). Light surfaces only; Inter throughout; no logo redrawn (the Tervory logo appears only inside the existing Trigger / Menu instance).

### Sources read and reused

- Page 26 · Client sign-on and ChatGPT import: Sign-on / Notice **823:38** (Error, Info, Success), Sign-on / Choice **823:57**, Sign-on / Progress bar **823:39**, and its frame layout (Zin.Zan / Frame header **766:11** on every frame).
- Page 2 · CRM (Trigger CRM frames, e.g. Contacts / List **97:2245** and **97:2484**): Trigger / Menu desktop **180:8387**, Trigger / Mobile bar **180:8550**, Table header **43:389**, page background, heading style and table rows. Desktop frames sit inside the Trigger shell; mobile frames use the Trigger mobile bar.
- Page 10 · Rig cart (US): RetailerAdmin button primary **289:13945** and secondary **289:13947**, RetailerAdmin label/input **289:13953**.

New local components (frame **827:26801**, [screenshot](evidence/p27/components.png)): Import and export / Tabs **827:26838** (Import, Export, Connected accounts, History); Steps **827:26879** (Step 1–5 of 5); Tag **827:26890** (New, Updated, Unchanged, Rejected, Info); Count **827:26897** (Default, Rejected); Select **827:26898**; Mapping row **827:27812** (Desktop and Mobile × Suggested, Edited, Missing, Skipped).

### How the page answers the brief

- **Import (I1–I16):** choose what to import (contacts, companies, opportunities, notes, products, records, watch targets) and where from (a file or a connected account) → upload (progress; too large; unsupported file; file read with the detected encoding, separator and heading row shown and changeable) → column mapping (suggested, edited and saved for next time, required field missing with Continue off) → preview (new, updated, unchanged and rejected counts; each rejected row with its reason, including a refusal by the product's own rules) → Confirm → running (can leave the page) → done → undo (confirm shows what it removes, restores and leaves alone; undo done) → errors (import stopped and resumable without duplicates; role not allowed).
- **Export (E1–E4):** kind, filter, format (CSV, Excel .xlsx, JSON, vCard .vcf for contacts only), personal data included or left out, and who may export it (admins with personal data, members without; every export logged) → personal data not allowed for a member → preparing (can leave) → ready to download.
- **Connected accounts (C1–C6):** connect (Google Contacts, Microsoft 365, HubSpot, Salesforce, and the client's store through Rig, named as text only) → connected (read-only by default) → read-only import (then the same match, preview and Confirm steps) → write-back Confirm (separate, every time, with the changes listed) → disconnect → failed.
- **History (H1–H2):** past imports, exports and write-backs with what, who, when, rows, status and undo where allowed (imports only); empty state.
- **Wording table:** frame **834:4200** lists 234 rows (frame, element, proposed text) read from the 1440 frames; the 375 frames use the same words. Rows used by several frames list every frame. [Screenshot](evidence/p27/wording-table.png).

### Points for the founder before approval

1. Bracketed values (names, files, counts, sizes, dates, `[size limit]`, `[kind]`, `[product]`, `[account name]`) are placeholders, not client data and not decided limits.
2. The kinds listed (Trigger CRM contacts, companies, opportunities and notes; Rig products; Base records; Tiger watch targets) follow the data-exchange brief; other products' kinds would appear the same way once registered.
3. The connector list follows the plan's connectors; the names are text only, and each is a proposal until its official connector exists.
4. Proposed rules shown in wording: undo is for imports only; an undo leaves records edited since the import alone (I13); members can export without personal data (E1, E2). Each needs the founder's OK.
5. Disabled buttons (I8, E2) are shown at 40% opacity on the existing primary button; there is no disabled variant yet.

### Frames and screenshots

| Screen | 1440 frame | 375 frame | Screenshots |
|---|---|---|---|
| I1 · Import · choose · Proposed 26 Nov | [829:7916](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=829-7916) | [829:8129](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=829-8129) | [1440](evidence/p27/i1-1440.png) · [375](evidence/p27/i1-375.png) |
| I2 · Upload · in progress · Proposed 26 Nov | [829:8222](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=829-8222) | [829:8343](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=829-8343) | [1440](evidence/p27/i2-1440.png) · [375](evidence/p27/i2-375.png) |
| I3 · Upload · file too large · Proposed 26 Nov | [830:393](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=830-393) | [830:509](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=830-509) | [1440](evidence/p27/i3-1440.png) · [375](evidence/p27/i3-375.png) |
| I4 · Upload · unsupported file · Proposed 26 Nov | [830:544](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=830-544) | [830:660](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=830-660) | [1440](evidence/p27/i4-1440.png) · [375](evidence/p27/i4-375.png) |
| I5 · Upload · file read (encoding and separator detected) · Proposed 26 Nov | [830:695](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=830-695) | [830:876](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=830-876) | [1440](evidence/p27/i5-1440.png) · [375](evidence/p27/i5-375.png) |
| I6 · Column mapping · suggested · Proposed 26 Nov | [830:985](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=830-985) | [830:1154](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=830-1154) | [1440](evidence/p27/i6-1440.png) · [375](evidence/p27/i6-375.png) |
| I7 · Column mapping · edited and saved · Proposed 26 Nov | [830:1233](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=830-1233) | [830:1407](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=830-1407) | [1440](evidence/p27/i7-1440.png) · [375](evidence/p27/i7-375.png) |
| I8 · Column mapping · required field missing · Proposed 26 Nov | [830:1491](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=830-1491) | [830:1663](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=830-1663) | [1440](evidence/p27/i8-1440.png) · [375](evidence/p27/i8-375.png) |
| I9 · Preview (new, updated, unchanged, rejected with reasons) · Proposed 26 Nov | [831:1421](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=831-1421) | [831:1649](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=831-1649) | [1440](evidence/p27/i9-1440.png) · [375](evidence/p27/i9-375.png) |
| I10 · Confirm · Proposed 26 Nov | [831:1815](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=831-1815) | [831:1944](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=831-1944) | [1440](evidence/p27/i10-1440.png) · [375](evidence/p27/i10-375.png) |
| I11 · Running (can leave the page) · Proposed 26 Nov | [831:1992](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=831-1992) | [831:2114](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=831-2114) | [1440](evidence/p27/i11-1440.png) · [375](evidence/p27/i11-375.png) |
| I12 · Done · Proposed 26 Nov | [831:2155](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=831-2155) | [831:2280](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=831-2280) | [1440](evidence/p27/i12-1440.png) · [375](evidence/p27/i12-375.png) |
| I13 · Undo · confirm (what it removes and restores) · Proposed 26 Nov | [831:2325](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=831-2325) | [831:2443](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=831-2443) | [1440](evidence/p27/i13-1440.png) · [375](evidence/p27/i13-375.png) |
| I14 · Undo · done · Proposed 26 Nov | [831:2480](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=831-2480) | [831:2587](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=831-2587) | [1440](evidence/p27/i14-1440.png) · [375](evidence/p27/i14-375.png) |
| I15 · Error · import stopped · Proposed 26 Nov | [831:2613](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=831-2613) | [831:2729](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=831-2729) | [1440](evidence/p27/i15-1440.png) · [375](evidence/p27/i15-375.png) |
| I16 · Error · not allowed · Proposed 26 Nov | [831:2764](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=831-2764) | [831:2871](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=831-2871) | [1440](evidence/p27/i16-1440.png) · [375](evidence/p27/i16-375.png) |
| E1 · Export · choose (kind, filter, format, personal data, who may export) · Proposed 26 Nov | [832:2449](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=832-2449) | [832:2654](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=832-2654) | [1440](evidence/p27/e1-1440.png) · [375](evidence/p27/e1-375.png) |
| E2 · Export · personal data not allowed · Proposed 26 Nov | [832:2784](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=832-2784) | [832:2992](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=832-2992) | [1440](evidence/p27/e2-1440.png) · [375](evidence/p27/e2-375.png) |
| E3 · Export · preparing · Proposed 26 Nov | [832:3125](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=832-3125) | [832:3237](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=832-3237) | [1440](evidence/p27/e3-1440.png) · [375](evidence/p27/e3-375.png) |
| E4 · Export · ready to download · Proposed 26 Nov | [832:3268](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=832-3268) | [832:3386](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=832-3386) | [1440](evidence/p27/e4-1440.png) · [375](evidence/p27/e4-375.png) |
| C1 · Connected accounts · connect · Proposed 26 Nov | [833:6588](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=833-6588) | [833:6722](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=833-6722) | [1440](evidence/p27/c1-1440.png) · [375](evidence/p27/c1-375.png) |
| C2 · Connected accounts · connected · Proposed 26 Nov | [833:6775](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=833-6775) | [833:6927](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=833-6927) | [1440](evidence/p27/c2-1440.png) · [375](evidence/p27/c2-375.png) |
| C3 · Connected accounts · read-only import · Proposed 26 Nov | [833:6998](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=833-6998) | [833:7148](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=833-7148) | [1440](evidence/p27/c3-1440.png) · [375](evidence/p27/c3-375.png) |
| C4 · Connected accounts · write-back confirm · Proposed 26 Nov | [833:7220](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=833-7220) | [833:7383](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=833-7383) | [1440](evidence/p27/c4-1440.png) · [375](evidence/p27/c4-375.png) |
| C5 · Connected accounts · disconnect · Proposed 26 Nov | [833:7472](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=833-7472) | [833:7580](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=833-7580) | [1440](evidence/p27/c5-1440.png) · [375](evidence/p27/c5-375.png) |
| C6 · Connected accounts · failed · Proposed 26 Nov | [833:7607](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=833-7607) | [833:7747](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=833-7747) | [1440](evidence/p27/c6-1440.png) · [375](evidence/p27/c6-375.png) |
| H1 · History · Proposed 26 Nov | [833:7807](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=833-7807) | [833:8031](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=833-8031) | [1440](evidence/p27/h1-1440.png) · [375](evidence/p27/h1-375.png) |
| H2 · History · empty · Proposed 26 Nov | [833:8222](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=833-8222) | [833:8329](https://www.figma.com/design/ZnphBOJU6657tohGLD3IzS?node-id=833-8329) | [1440](evidence/p27/h2-1440.png) · [375](evidence/p27/h2-375.png) |
