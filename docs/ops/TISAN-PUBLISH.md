# Tisan: publish a stored build for review (Cloudflare)

Founder, 7 Dec 2026: generated sites are hosted in the private sites repository
(Tervory-AI/tervory-client-sites) for review and testing. At go-live each site moves to
the client's own hosting under their own account, using the handover package. Managed
hosting on Tervory's side is a later paid add-on. Coolify, which used to serve the
`site/**` branches, is gone; review hosting is Cloudflare.

## Founder setup (server day)

1. `TISAN_SITES_REPO` on Tank: `Tervory-AI/tervory-client-sites` (private, has `main`).
2. `TISAN_GITHUB_TOKEN` on Tank: a fine-grained token for **that repository only**,
   with **Contents**, **Workflows** and **Actions** read and write. Nothing else. It is
   never sent to the room, logged, journalled or returned.
3. Org secrets `CLOUDFLARE_API_TOKEN` (Workers Scripts: Edit, D1: Edit) and
   `CLOUDFLARE_ACCOUNT_ID` available to tervory-client-sites (already used by Tank's
   own workflows). Nothing is registered per site.

## How a publish runs

`POST /v1/tisan/publish/build` (founder, Workspace key) with `tenant_id`, `slug`, `build`
and a new `operation_id`. The room:

1. Reads the stored, checked build (`/data/builds/<tenant>/<slug>/<build>.tar.gz` and its
   manifest); unsafe or unchecked archives are refused before any call.
2. Commits every file to `site/<tenant>/<slug>` through Tank's `/v1/tisan/publish/git`
   (one blob per file, one tree without `base_tree`, one non-force branch update).
3. Asks Tank's `/v1/tisan/publish/review` to dispatch `review.yml` on `main` for that
   branch and exact commit. Tank checks the branch tip is that commit and dispatches with
   `return_run_details`, so it knows the run id.
4. Waits (up to 13 minutes, then `pending`) on `/v1/tisan/publish/review/status`, which
   reads only that run (dispatch event, `review.yml`, run title = branch + commit). On
   success Tank reads the run's `review` artifact (`review.json`) and returns its
   `https://<worker>.<account>.workers.dev/` address.

`review.yml` builds the site with OpenNext in a job with no secrets, then deploys it in a
job that never runs site code: it creates the site's D1 database on first deploy, applies
the site's `migrations/`, writes its own Wrangler config and deploys Worker
`site-<slug>-<10 hex>`. Contact enquiries and quote requests are kept in that D1 database.

`succeeded` carries `details.url` and `details.commit`; `/publish/latest`, the pipeline card
(`awaiting_promote`) and the handover use them. Poll `POST /v1/tisan/publish/status` with the
same four fields after a timeout; never create a new operation to retry a pending one.

## Failure

A refusal before the Git write records `refused`. A lost acknowledgement after a possible
write records `unknown`; a failed run records `failed`. All three release the site: a review
deploy only replaces the review Worker, so the founder may publish again (a new commit and a
new run) after looking at the run in tervory-client-sites' Actions. A `pending` publish holds
the site until it resolves.

## Go-live: hand the site to the client's own hosting

`POST /v1/tisan/handover/create` with `tenant_id`, `slug` and the reviewed `build` (the latest
succeeded publish) returns the package's SHA-256 and size. `GET /v1/tisan/handover/download`
returns the `.tar.gz` (site files, `HOSTING.md`, `tervory-handover.json`). `HOSTING.md` walks
the client through their own Cloudflare account: `wrangler d1 create`, the migrations and
`npm run cf:deploy`. `GET /v1/tisan/handover/history` lists the reviewed build and past
handovers. All founder-only.

## Tests

Offline, in tervory-tisan: `tests/test_tisan_publish.py` runs the real Tank Git and review
route code against a fake GitHub (Git data, Actions dispatch, run, artifact zip behind a
signed link); `tests/test_tisan_handover.py`; the template's `tests/contact-store.test.ts`
and `tests/quote.test.ts` (D1 stores on a node:sqlite stand-in). No live publish is claimed
here: the first live run happens once the servers and the settings above are in place.
