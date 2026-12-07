# 1.2.0 — agents/radix/scanlib/dependencies.py read from Tank's mirror, no bundled copy

- No `engine.py`: the previous version kept a byte-for-byte copy of Radix's `agents/radix/scanlib/dependencies.py`. `run.py` now loads that file from Tank's mirror of Radix through `_owned()`, which walks up from the package to `agents/radix/scanlib/dependencies.py`. Tank's engine image ships it at `/app/agents/radix/scanlib/dependencies.py` (Gate 1 Tank pull request "ship the mirrored files skills read"). A change by Radix now reaches this skill through Radix's own lock pull request in Tank, where this version's evals run against it.
- `evals/cases.jsonl` and every other file are byte-for-byte 1.1.0 apart from that loader and `skill.yaml`'s version, so every approved case fingerprint carries over and the evals give the same result.
- Earlier versions are untouched. Approved packages are immutable, so this is a new version.

# 1.1.0

Candidate (lane D, grok/d-radix-osv). Needs evals and founder approval like any new version.

- Reads osv.sqlite (built at image build from the official OSV PyPI and npm exports by
  agents/radix/osv_bake.py) next to the OSV JSON files; only the packages a scan names are read.
- OSV range evaluation follows the spec: every introduced/fixed/last_affected event, explicit
  version lists, pre-releases sort before the release. PyPI names are PEP 503 normalised.
- Withdrawn advisories are skipped; MAL- (malicious package) advisories are critical; a PYSEC
  or CVE alias of a GHSA already reported for the same file and package is not repeated.
- Also reads pinned installs inside Dockerfiles (pip install name==version,
  npm/yarn/pnpm install name@version, ARG/ENV defaults filled in).

Existing versions 1.0.0 and 1.0.1 are untouched.
