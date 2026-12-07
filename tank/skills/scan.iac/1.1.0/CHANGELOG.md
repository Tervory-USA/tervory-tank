# 1.1.0 — agents/radix/scanlib/iac.py read from Tank's mirror, no bundled copy

- No `engine.py`: the previous version kept a byte-for-byte copy of Radix's `agents/radix/scanlib/iac.py`. `run.py` now loads that file from Tank's mirror of Radix through `_owned()`, which walks up from the package to `agents/radix/scanlib/iac.py`. Tank's engine image ships it at `/app/agents/radix/scanlib/iac.py` (Gate 1 Tank pull request "ship the mirrored files skills read"). A change by Radix now reaches this skill through Radix's own lock pull request in Tank, where this version's evals run against it.
- `evals/cases.jsonl` and every other file are byte-for-byte 1.0.0 apart from that loader and `skill.yaml`'s version, so every approved case fingerprint carries over and the evals give the same result.
- `evals/fixtures/clean/Dockerfile` (an example file; no eval case reads it) now pins its base image by digest, as Tank's install-pin check asks of every Dockerfile. 1.1.0 was never locked into Tank or approved.
- Earlier versions are untouched. Approved packages are immutable, so this is a new version.

# 1.0.0

Candidate; founder approval in Skala is required.

- Checkov 3.3.21 (Apache-2.0), isolated at `/opt/checkov` in the Radix image.
- One finding per failed check, with Checkov's rule ID and check text only.
  Severity is `unknown`; IaC findings alone never block a build.
- No downloads, external modules, platform calls, source execution or external
  Python checks. Same skipped folders and proxy network block as scan.static.
- Missing, failed or timed-out Checkov is `not run`, never a clean scan.
- Five eval cases: open Terraform security group, privileged Kubernetes pod,
  root Dockerfile, clean Terraform/Dockerfile set and empty-input refusal.
  Expected rule sets were captured from this pinned Checkov in a Radix image
  with `--network none`; the adjacent fixture files match the case inputs.
- Engine is a byte copy of `agents/radix/scanlib/iac.py`. Skala executes the
  cases through Radix's room-key-only `/evals/run`, using its existing room path.

Review checkpoint: the intentionally unsafe Docker and Kubernetes fixture data
use `.fixture` filenames so they cannot be mistaken for deployable configuration.
Eval input filenames, contents, Checkov rules and engine bytes are unchanged.
