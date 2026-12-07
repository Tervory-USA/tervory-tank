# 1.1.0 — agents/tiger/page_guard.py read from Tank's mirror, no bundled copy

- No `page_guard.py`: the previous version kept a byte-for-byte copy of Tiger's `agents/tiger/page_guard.py`. `rules.py` now loads that file from Tank's mirror of Tiger through `_owned()`, which walks up from the package to `agents/tiger/page_guard.py`. Tank's engine image ships it at `/app/agents/tiger/page_guard.py` (Gate 1 Tank pull request "ship the mirrored files skills read"). A change by Tiger now reaches this skill through Tiger's own lock pull request in Tank, where this version's evals run against it.
- `evals/cases.jsonl` and every other file are byte-for-byte 1.0.0 apart from that loader and `skill.yaml`'s version, so every approved case fingerprint carries over and the evals give the same result.
- Earlier versions are untouched. Approved packages are immutable, so this is a new version.

# 1.0.0

Pin the pure page_guard and domain_playbooks rules from main 3f469b0 (#391).
The only source changes are package-local imports and a typed JSON operation
adapter. Three independent public paths promote a marker, three consecutive
failures retire it, and stale generations cannot revive it. Public paths and DOM
selectors remain hashed; tenant observations stay in the owning room database.
No model, HTML fetch, database connection or constructed SQL in this package.
