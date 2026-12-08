# The servers' own databases

Founder, 8 Dec 2026: Postgres, Redis and Qdrant run on servers a and b themselves, for the main
stack and for ZA, with nightly backups in Cloudflare R2. There is no database provider account.

## How it works

- **Postgres** (`postgres`, `za-postgres`; this folder's image: Postgres 16 plus pgBackRest).
  One server is the primary and takes writes; the other is a standby that replays the primary's
  changes from R2. The two servers never talk to each other: R2 is both the backup and the
  copy path.
  - Every change is pushed to R2 within a minute (WAL archiving); a full encrypted backup runs
    every night at 02:00 UTC on the primary. pgBackRest keeps 14 full backups.
  - Who is primary is decided by a lease object in R2 (`servers-db/<stanza>-lease.json`), written
    only with R2's conditional writes. The primary renews it every 15 s. If it cannot for 2
    minutes it stops taking writes; once the lease has been expired for a minute more the
    standby takes it over and becomes the primary (about 6 minutes in all, at most about a
    minute of changes at risk). The old primary, when it comes back, keeps its data aside in
    `diverged/` and rejoins as the standby.
  - `:8081/role` answers 200 only on the writable primary, and server-health includes it, so
    Cloudflare sends traffic to the server holding the database.
  - Backups are encrypted with a passphrase the release derives from `BACKUP_AGE_KEY`
    (`passphrase.py`), so there is no extra secret to keep.
- **Redis** runs on each server, used as a cache and queue (nothing in it needs a backup).
- **Qdrant** runs on each server. The nightly `r2-backup` (primary only) snapshots it to R2;
  `qdrant-follow` refills the other server's Qdrant from those snapshots every night, and any
  empty Qdrant at start.

## Server day: the day-one move (once)

Before server a first starts, run the **Day-one move of the backups into the servers' own
database** workflow (`restore-to-servers.yml`, databases: both). For each database it restores
the newest encrypted backup into this image on a GitHub runner, proves it with every restore
check (row counts, schema, row-level security, tenant isolation), moves the sign-in database
in, and takes the first full backup into R2. Server a restores that backup on its first start
and becomes the primary; server b restores it as the standby. The workflow refuses a database
the servers already hold, so running it twice changes nothing.

## Tested

- `tests/test_servers_db.py`: the lease, takeover, fencing, nightly backup and the day-one
  move's refusals, against an in-memory R2 with its conditional-write rules.
- `tests/test_servers_db_drill.py` (`servers-db.yml`, on every change here and weekly): real
  containers and pgBackRest against a local S3: first backup, the standby following, a takeover
  when a stops, a rejoins without taking writes, and a fresh server c restored from the backup.
- Alerts (`ops/servers/monitoring/alerts.json`): no full backup in 26 hours (main, ZA), a
  takeover or step-down, the standby more than 1 GB behind, repeated guard or refill failures.
