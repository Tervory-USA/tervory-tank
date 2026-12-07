# 1.1.0 — agents/rig/rigbox/ground.py read from Tank's mirror, no bundled copy

- No `ground.py`: the previous version kept a byte-for-byte copy of Rig's `agents/rig/rigbox/ground.py`. `run.py` now loads that file from Tank's mirror of Rig through `_owned()`, which walks up from the package to `agents/rig/rigbox/ground.py`. Tank's engine image ships it at `/app/agents/rig/rigbox/ground.py` (Gate 1 Tank pull request "ship the mirrored files skills read"). A change by Rig now reaches this skill through Rig's own lock pull request in Tank, where this version's evals run against it.
- `evals/cases.jsonl` and every other file are byte-for-byte 1.0.1 apart from that loader and `skill.yaml`'s version, so every approved case fingerprint carries over and the evals give the same result.
- Earlier versions are untouched. Approved packages are immutable, so this is a new version.

# 1.0.1

Eval-only patch: adds refusal evidence and deterministic expectations. Runtime code is copied unchanged from 1.0.0. Existing versions are untouched.
