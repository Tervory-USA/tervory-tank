# 1.2.0 — agents/radix/scanlib/secrets.py read from Tank's mirror, no bundled copy

- No `engine.py`: the previous version kept a byte-for-byte copy of Radix's `agents/radix/scanlib/secrets.py`. `run.py` now loads that file from Tank's mirror of Radix through `_owned()`, which walks up from the package to `agents/radix/scanlib/secrets.py`. Tank's engine image ships it at `/app/agents/radix/scanlib/secrets.py` (Gate 1 Tank pull request "ship the mirrored files skills read"). A change by Radix now reaches this skill through Radix's own lock pull request in Tank, where this version's evals run against it.
- `evals/cases.jsonl` and every other file are byte-for-byte 1.1.0 apart from that loader and `skill.yaml`'s version, so every approved case fingerprint carries over and the evals give the same result.
- Earlier versions are untouched. Approved packages are immutable, so this is a new version.

# 1.1.0

Share the unchanged deterministic scanner with Tisan for tenant-scoped build quality checks through Tank. Existing approved versions remain untouched; this package requires founder approval.

# 1.0.1

Eval-only patch: adds refusal evidence and deterministic expectations. Runtime code is copied unchanged from 1.0.0. Existing versions are untouched.
