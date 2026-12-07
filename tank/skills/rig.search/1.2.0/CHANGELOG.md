# 1.2.0 — agents/rig/rigbox/logic.py read from Tank's mirror, no bundled copy

- No `pure.py`: the previous version kept a byte-for-byte copy of Rig's `agents/rig/rigbox/logic.py`. `run.py` now loads that file from Tank's mirror of Rig through `_owned()`, which walks up from the package to `agents/rig/rigbox/logic.py`. Tank's engine image ships it at `/app/agents/rig/rigbox/logic.py` (Gate 1 Tank pull request "ship the mirrored files skills read"). A change by Rig now reaches this skill through Rig's own lock pull request in Tank, where this version's evals run against it.
- `evals/cases.jsonl` and every other file are byte-for-byte 1.1.0 apart from that loader and `skill.yaml`'s version, so every approved case fingerprint carries over and the evals give the same result.
- Earlier versions are untouched. Approved packages are immutable, so this is a new version.

# 1.1.0

Minor release for a code change. `pure.py` now passes a product row's `availability` (only `status` and `eta`) through to the shopper result, which Locate (cross-store fulfilment) uses for out-of-stock items. Nothing else in the result changes.

- `pure.py` is byte-identical to `agents/rig/rigbox/logic.py`.
- `run.py` and the eval cases are copied from 1.0.1. rig.search adds one case for a row that carries availability.
- 1.0.0 and 1.0.1 are untouched (approved versions stay immutable). 1.1.0 needs Skala evals and founder approval on its own.
