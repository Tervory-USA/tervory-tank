"""Founder-approved Tervor base checkpoints, pinned to exact Hub commits.

Founder decision, 25 Nov 2026 18:04 PT (Tervory project, plan/DECISIONS-2026-11-25.md):
Tervor Code is LoRA-trained on Qwen/Qwen3.8-27B. Qwen/Qwen3-Coder-Next is the
fallback, used only when the automatic base bake-off (tervor_bakeoff) picks it.
Tervor Lite stays on its Qwen base. Counsel confirms licences: the licence and
source are recorded here, never used to filter.

Evidence, read 26 Nov 2026 from the Hub API (https://huggingface.co/api/models/<id>
and its /tree/<revision> listing; hashes checked against the downloaded bytes):
the commit ``revision``, the SHA-256 of config.json (its git blob id matched the
listing), the git blob id and size of model.safetensors.index.json, and the LFS
SHA-256 of the first weight shard. The trainer re-checks the config and index on
download, so a moved or rewritten checkpoint cannot be trained by accident.

HF_TRAIN_BASE_MODEL / HF_TRAIN_BASE_REVISION stay overrides (the existing trainer
reads them). For Tervor Code an empty override means the pin below; an override
that names any other base, or the fallback without a bake-off win, is refused.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import os

DECISION = ('Founder approval 25 Nov 2026 18:04 PT, Tervory project plan/DECISIONS-2026-11-25.md: '
            'Tervor Code base Qwen/Qwen3.8-27B; fallback Qwen/Qwen3-Coder-Next only on a bake-off win')


@dataclass(frozen=True)
class Base:
    model: str
    revision: str
    licence: str
    source: str
    architecture: str          # config.json model_type
    auto_class: str            # Hub transformersInfo.auto_model
    multimodal: bool           # vision tower present; Tervor trains and serves text only
    parameters: int            # Hub safetensors total
    active_parameters: int     # per decoded token (dense: all of them)
    config_sha256: str | None
    config_blob: str | None
    index_blob: str | None
    index_size: int | None
    first_shard_sha256: str | None
    role: str                  # 'default' or 'fallback'
    decision: str = DECISION

    def card(self) -> dict:
        return dict(source=self.source, licence=self.licence, base=self.model, base_revision=self.revision)

    def record(self) -> dict:
        return asdict(self)


QWEN38_27B = Base(
    model='Qwen/Qwen3.8-27B', revision='37561816e66b5b9153b1b64c10968c18c1e6f4a0',
    licence='apache-2.0', source='https://hf.co/Qwen/Qwen3.8-27B', architecture='qwen3_5',
    auto_class='AutoModelForMultimodalLM', multimodal=True,
    parameters=27_781_427_952, active_parameters=27_781_427_952,
    config_sha256='191e0af232104ed8b65258cf3fb2b842e288008baca7633c11b82a1ac7203aab',
    config_blob='706cebd746c4b6f2b1d1f892630867acfdfd3df8',
    index_blob='da35e3c564457dface7d138f0b6cac284ff8958c', index_size=112_216,
    first_shard_sha256='ba0ce20aae489ad196733da5064bcdf159a1fe84f53336648196e1ebb7751b1c',
    role='default')

# Hub listing: 80B mixture of experts, about 3B active per token.
QWEN3_CODER_NEXT = Base(
    model='Qwen/Qwen3-Coder-Next', revision='a7fbcb5c0e12d62a448eaa0e260346bf5dcc0feb',
    licence='apache-2.0', source='https://hf.co/Qwen/Qwen3-Coder-Next', architecture='qwen3_next',
    auto_class='AutoModelForCausalLM', multimodal=False,
    parameters=79_674_391_296, active_parameters=3_000_000_000,
    config_sha256=None, config_blob=None, index_blob=None, index_size=None, first_shard_sha256=None,
    role='fallback')

CODE = (QWEN38_27B, QWEN3_CODER_NEXT)
MODEL, REVISION = 'HF_TRAIN_BASE_MODEL', 'HF_TRAIN_BASE_REVISION'


class NotApproved(ValueError):
    """The configured base is not the founder-approved checkpoint."""


def by_model(model: str) -> Base | None:
    return next((base for base in CODE if base.model == model), None)


def code_base(environ=None, *, bakeoff: dict | None = None) -> Base:
    """The Tervor Code base: the pin, or the fallback only after a sealed bake-off win."""
    environ = os.environ if environ is None else environ
    model, revision = environ.get(MODEL, '').strip(), environ.get(REVISION, '').strip()
    from training_jobs import tervor_bakeoff
    winner = tervor_bakeoff.winner(bakeoff if bakeoff is not None else tervor_bakeoff.latest())
    default = by_model(winner) or QWEN38_27B
    if not model and not revision:
        return default
    chosen = by_model(model)
    if chosen is None:
        raise NotApproved(f'{model or "(empty)"} is not a founder-approved Tervor Code base')
    if revision and revision != chosen.revision:
        raise NotApproved('Tervor Code bases are pinned to their recorded Hub commit')
    if chosen.role == 'fallback' and chosen.model != winner:
        raise NotApproved('Qwen3-Coder-Next is used only after it wins the base bake-off')
    return chosen


def for_report(environ=None) -> tuple[Base, str | None]:
    """Offline preflights report the approved base and why an ambient override is refused."""
    try:
        return code_base(environ), None
    except NotApproved as error:
        return code_base({}), str(error)


def git_blob(data: bytes) -> str:
    return hashlib.sha1(b'blob %d\0' % len(data) + data, usedforsecurity=False).hexdigest()


def check_files(base: Base, config: bytes, index: bytes | None) -> None:
    """Downloaded bytes must be the pinned ones (config SHA-256, index git blob)."""
    if base.config_sha256 and hashlib.sha256(config).hexdigest() != base.config_sha256:
        raise NotApproved('config.json does not match the pinned checkpoint')
    if base.index_blob and (index is None or len(index) != base.index_size or git_blob(index) != base.index_blob):
        raise NotApproved('model.safetensors.index.json does not match the pinned checkpoint')


def vllm_args(base: Base, *, adapters: dict[str, str] | None = None) -> list[str]:
    """Text-only multi-LoRA serving arguments for the existing hf-scale-zero path."""
    args = ['--model', base.model, '--revision', base.revision, '--tokenizer-revision', base.revision,
            '--enable-lora', '--max-lora-rank', '16', '--quantization', 'fp8']
    if base.multimodal:
        # The vision tower is never loaded or fed; Tervor Code is text in, text out.
        args += ['--limit-mm-per-prompt', '{"image":0,"video":0}']
    if adapters:
        args += ['--lora-modules', *(f'{name}={path}' for name, path in sorted(adapters.items()))]
    return args


def serving_matches(base: Base, declared: dict) -> bool:
    """A Tervor Code roster entry names the pinned base and serves it text-only."""
    return (declared.get('base') == base.model and declared.get('base_revision') == base.revision
            and (not base.multimodal or declared.get('text_only') is True))
