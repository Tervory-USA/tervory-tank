# Tag Lens — base.tag_lens@1.0.0

A pure-code Base skill for company tracking fingerprints. No model calls or paid services.

Reads only a company's public homepage (following checked redirects) and `https://www.googletagmanager.com/gtm.js?id=GTM-…` for container IDs found there. It never executes JavaScript, renders a browser, sends analytics events, follows page links, fetches custom tagging endpoints, logs in, or bypasses a block. It collects company configuration only, never visitors, people, cookies or user identifiers. Raw HTML/JS and unrelated CSV columns are not stored.

Public reads use `Tervory Base Tag Lens/1.0 (+https://tervory.com)`, a 10-second DNS/request/body timeout, no automatic retries, at most 20 checked redirects, and Tank's existing 2 MB public-file bound. Private destinations and authenticated addresses are refused; DNS answers are checked and the connection pinned with the original Host/SNI. Each hop is anonymous. PostgreSQL advisory locks serialize requests per host across workers; every slot waits one second, including after restart. Local offline transport tests use a fake clock and responses. Blocks/errors leave an empty or partial fingerprint with a plain note, never invented evidence.

`scan` accepts `domains: [...]`, one `domain`, or `csv` text (a `domain`/`website` column, or one domain per line). It returns `{run_id, status, pending, records}`. `enqueue` persists the queue without fetching; `resume` takes `run_id`. Supplying the same run ID with the same domains resumes, without fetching completed rows again. A fresh run ID adds a dated row for every domain. Invalid input is rejected before enqueueing. Cancellation rolls back only the current row. Use `enqueue` first for large batches, then resume from a worker. No schedule is installed by this package.

Base's existing `agent_base.tasks` and `agent_base.records` hold the queue, history and diffs, marked `base.tag_lens`. No new database or schema. Base must already have initialized its tables. Skala supplies the authenticated tenant and Tank pool; room callers can bind their existing pool and authenticated tenant with `TagLens(pool, tenant_id)`. A worker reuses its record connection for host pacing; concurrent workers do not need extra pool slots. No tenant is accepted from skill input.

Each `records` item has `domain`, UTC `checked_at`, `gtm_ids`, `ga4_ids`, `ads`, ordered unique `events`, `platforms`, `server_side`, `notes`, and `changes`. `ads` contains distinct `(conversion_id, label)` pairs, not an AW-ID count; each carries `value`, `currency` and `value_status`. Literal 0/1 and macro/variable references are `placeholder`; unresolved computed or missing values are `dynamic`; other finite numbers are `literal`. Unresolved values/currencies are null; variable expressions are never retained. Duplicate conflicting values are noted. `ads_ids` also preserves AW IDs without labels. `platform_ids` preserves public Meta, TikTok, LinkedIn, Microsoft UET and other recognized platform configuration IDs alongside platform names.

A custom-domain `gtm.js` script is evidence for `server_side: true`; only observed Google script sources give false; no evidence gives `unknown`. This is a public configuration signal, not proof of actual server execution, spend, firing, attribution or conversions. Consent-gated, dynamically constructed, obfuscated and private configuration can be absent from public files. Empty results still have empty arrays and `server_side: unknown`.

Changes compare the prior dated row in the same tenant: events/platforms added and removed, and conversion values/currencies/status changed (including conversion additions/removals). The first observation has an empty diff. Failed/partial reads have notes and may show apparent removals; consumers must inspect notes before interpreting those as configuration changes.

Tiger uses the tenant-bound `await client.get_tracking_fingerprint(domain)` to receive `{record, changes}` without fetching. Before the first run both are null. The skill's `latest` operation and `get_tracking_fingerprint(domain, ctx=authenticated_context)` expose the same read. No new HTTP route or authentication scheme is introduced.

Batch command, from the existing Tank/Base Python environment (`DATABASE_URL` names the existing Base store):

```sh
python tank/skills/base.tag_lens/1.0.0/run.py --tenant TENANT_UUID --csv companies.csv
python tank/skills/base.tag_lens/1.0.0/run.py --tenant TENANT_UUID --resume RUN_UUID
```

The command prints its resumable run ID first, then one JSON fingerprint per domain. In a split checkout use `vendor/tervory-tank/tank` on `PYTHONPATH`. `parse` is an explicit offline operation accepting saved `html`, `containers` and `checked_at`; it writes nothing and never accesses the network. The saved fixtures, evals and PostgreSQL integration tests run through `scripts/check.sh` in Codex. This package remains a candidate until the existing Skala approval flow approves it.
