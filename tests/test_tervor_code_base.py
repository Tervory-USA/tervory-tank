"""Tervor Code base: the founder pin, refused overrides, and the bake-off rule (fakes only)."""
import asyncio
from decimal import Decimal
import hashlib
import json

import pytest

import tervor_bakeoff as bakeoff
import tervor_base
import tervor_code
from training_jobs import train

PIN = tervor_base.QWEN38_27B
NEXT = tervor_base.QWEN3_CODER_NEXT


def qwen38_config() -> bytes:
    """Qwen/Qwen3.8-27B config.json at the pinned commit, rebuilt from its published values."""
    text = dict(attention_bias=False, attention_dropout=0.0, attn_output_gate=True, bos_token_id=248044,
        dtype='bfloat16', eos_token_id=248044, full_attention_interval=4, head_dim=256, hidden_act='silu',
        hidden_size=5120, initializer_range=0.02, intermediate_size=17408,
        layer_types=(['linear_attention'] * 3 + ['full_attention']) * 16, linear_conv_kernel_dim=4,
        linear_key_head_dim=128, linear_num_key_heads=16, linear_num_value_heads=48, linear_value_head_dim=128,
        mamba_ssm_dtype='float32', max_position_embeddings=262144, model_type='qwen3_5_text',
        mtp_num_hidden_layers=1, mtp_use_dedicated_embeddings=False, num_attention_heads=24, num_hidden_layers=64,
        num_key_value_heads=4, output_gate_type='swish', pad_token_id=None, partial_rotary_factor=0.25,
        rms_norm_eps=1e-06, rope_parameters=dict(mrope_interleaved=True, mrope_section=[11, 11, 10],
        partial_rotary_factor=0.25, rope_theta=10000000, rope_type='default'), tie_word_embeddings=False,
        use_cache=True, vocab_size=248320)
    vision = dict(deepstack_visual_indexes=[], depth=27, hidden_act='gelu_pytorch_tanh', hidden_size=1152,
        in_channels=3, initializer_range=0.02, intermediate_size=4304, model_type='qwen3_5', num_heads=16,
        num_position_embeddings=2304, out_hidden_size=5120, patch_size=16, spatial_merge_size=2, temporal_patch_size=2)
    config = dict(architectures=['Qwen3_5ForConditionalGeneration'], image_token_id=248056,
        language_model_only=False, model_type='qwen3_5', text_config=text, tie_word_embeddings=False,
        transformers_version='5.8.0.dev0', video_token_id=248057, vision_config=vision,
        vision_end_token_id=248054, vision_start_token_id=248053)
    return json.dumps(config, indent=4).encode()


def test_pin_is_an_exact_commit_with_its_file_evidence():
    assert PIN.model == 'Qwen/Qwen3.8-27B' and PIN.revision == '37561816e66b5b9153b1b64c10968c18c1e6f4a0'
    assert PIN.licence == 'apache-2.0' and PIN.revision != 'main' and len(PIN.revision) == 40
    assert PIN.architecture == 'qwen3_5' and PIN.multimodal and PIN.auto_class == 'AutoModelForMultimodalLM'
    assert NEXT.revision == 'a7fbcb5c0e12d62a448eaa0e260346bf5dcc0feb' and NEXT.role == 'fallback'
    config = qwen38_config()
    # The Hub tree lists this git blob id for config.json at the pinned commit.
    assert tervor_base.git_blob(config) == PIN.config_blob and len(config) == 4312
    assert hashlib.sha256(config).hexdigest() == PIN.config_sha256
    assert 'Founder approval 25 Nov 2026 18:04 PT' in PIN.decision


def test_gpu_trainer_copy_matches_the_pin():
    for base in tervor_base.CODE:
        copy = train.CODE_BASES[base.model]
        assert copy == dict(revision=base.revision, licence=base.licence, multimodal=base.multimodal,
                            config_sha256=base.config_sha256, index_blob=base.index_blob, index_size=base.index_size)
    assert next(iter(train.CODE_BASES)) == PIN.model and train.TEXT_ONLY == {'qwen3_5'}


def test_pinned_base_is_the_default_and_unapproved_overrides_are_refused():
    assert tervor_base.code_base({}) == PIN
    assert tervor_base.code_base({'HF_TRAIN_BASE_MODEL': PIN.model, 'HF_TRAIN_BASE_REVISION': PIN.revision}) == PIN
    assert train.code_base('', '') == (PIN.model, PIN.revision)
    for env in ({'HF_TRAIN_BASE_MODEL': 'Qwen/Qwen3-4B'},
                {'HF_TRAIN_BASE_MODEL': 'meta-llama/Llama-4', 'HF_TRAIN_BASE_REVISION': 'a' * 40},
                {'HF_TRAIN_BASE_MODEL': PIN.model, 'HF_TRAIN_BASE_REVISION': 'main'},
                {'HF_TRAIN_BASE_MODEL': PIN.model, 'HF_TRAIN_BASE_REVISION': 'b' * 40},
                {'HF_TRAIN_BASE_REVISION': PIN.revision},
                {'HF_TRAIN_BASE_MODEL': NEXT.model, 'HF_TRAIN_BASE_REVISION': NEXT.revision}):
        with pytest.raises(tervor_base.NotApproved):
            tervor_base.code_base(env, bakeoff={})
    for base, revision in (('Qwen/Qwen3-4B', 'a' * 40), (PIN.model, 'main'), ('', PIN.revision)):
        with pytest.raises(ValueError, match='founder-approved'):
            train.code_base(base, revision)


def test_trainer_checks_the_downloaded_config_and_index():
    index = b'{"metadata": {}, "weight_map": {}}'
    with pytest.raises(ValueError, match='weight index'):
        train.verify_pinned(PIN.model, qwen38_config(), index)
    with pytest.raises(ValueError, match='config'):
        train.verify_pinned(PIN.model, qwen38_config() + b'\n', None)
    with pytest.raises(tervor_base.NotApproved):
        tervor_base.check_files(PIN, qwen38_config(), index)


def test_text_only_serving_arguments_for_the_multimodal_base():
    args = tervor_base.vllm_args(PIN, adapters={'tervor-code-1.0-opli-20261126': '/adapters/opli'})
    assert args[args.index('--revision') + 1] == PIN.revision
    assert args[args.index('--limit-mm-per-prompt') + 1] == '{"image":0,"video":0}'
    assert '--enable-lora' in args and 'tervor-code-1.0-opli-20261126=/adapters/opli' in args
    assert '--limit-mm-per-prompt' not in tervor_base.vllm_args(NEXT)
    declared = dict(kind='hf-scale-zero', artifact='private/opli', sha256='d' * 64, min_replicas=0,
                    base=PIN.model, base_revision=PIN.revision, text_only=True)
    assert tervor_base.serving_matches(PIN, declared)
    assert not tervor_base.serving_matches(PIN, {**declared, 'text_only': False})
    assert not tervor_base.serving_matches(PIN, {**declared, 'base_revision': 'e' * 40})


def test_preflight_names_the_pin_and_the_open_hardware_decision():
    flight = tervor_code.preflight(tervor_code.load())
    assert flight['base_model'] == PIN.model and flight['base_revision'] == PIN.revision
    assert flight['base_licence'] == 'apache-2.0' and flight['status'] == 'blocked'
    assert any('hardware' in item for item in flight['missing'])


# ---- bake-off --------------------------------------------------------------------------------

def fake(pass_rates: dict, *, cost=0.01, tokens=100, seen=None, worst=None):
    """Answers each task correctly for the first ``pass_rate`` share of tasks, per model."""
    cases = bakeoff.tasks()
    expected = {bakeoff.messages(c)[1]['content']: c for c in cases}
    async def generate(base, chat):
        case = expected[chat[1]['content']]
        if seen is not None:
            seen.append((base.model, case['id'], case['split']))
        index = [c['id'] for c in cases].index(case['id'])
        good = index < round(pass_rates[base.model] * len(cases))
        answer = case['expected'] if good else {'files': {}, 'commands': []}
        return dict(content=json.dumps(answer), cost_usd=cost, output_tokens=tokens)
    if worst is not None:
        generate.worst_case = lambda base, chat: worst
    return generate


def go(generate, limit='5'):
    return asyncio.run(bakeoff.bakeoff(generate, limit=Decimal(limit), estimate=Decimal('0.01')))


def test_bakeoff_uses_train_and_validation_only_and_scores_by_the_tasks():
    seen = []
    report = go(fake({PIN.model: 1., NEXT.model: 1.}, seen=seen))
    assert {split for _, _, split in seen} == {'train', 'validation'}
    gold = {c['id'] for c in tervor_code.load()['cases'] if c['split'] == 'gold'}
    assert not gold & {case for _, case, _ in seen}
    first = report['candidates'][0]
    assert first['pass_rate'] == 1. and first['solved'] == first['n'] == 3 and report['gold_holdout'] is False
    assert bakeoff.sealed(report) and report['winner'] == PIN.model


def test_default_stays_unless_the_fallback_wins_by_the_margin_at_no_worse_cost():
    assert bakeoff.MARGIN == .05
    # Three tasks: 2/3 vs 3/3 is a 33-point lead; equal results keep the default.
    assert go(fake({PIN.model: 2 / 3, NEXT.model: 1.}))['winner'] == NEXT.model  # 3B active is far cheaper per token
    assert go(fake({PIN.model: 1., NEXT.model: 1.}))['winner'] == PIN.model
    assert go(fake({PIN.model: 1., NEXT.model: 2 / 3}))['winner'] == PIN.model
    default = dict(status='complete', pass_rate=.80, gex63_fits=True, gex63_cost_per_solved=100.)
    assert bakeoff.decide(default, {**default, 'pass_rate': .849})[0] == PIN.model  # below the margin
    assert bakeoff.decide(default, {**default, 'pass_rate': .85})[0] == NEXT.model  # exactly the margin
    assert bakeoff.decide(default, {**default, 'pass_rate': .95, 'gex63_cost_per_solved': 101.})[0] == PIN.model
    assert bakeoff.decide(default, {**default, 'pass_rate': .95, 'gex63_fits': False})[0] == PIN.model
    assert bakeoff.decide({**default, 'status': 'capped'}, {**default, 'pass_rate': 1.})[0] == PIN.model


def test_bakeoff_stops_at_the_spend_cap():
    calls = []
    report = go(fake({PIN.model: 1., NEXT.model: 1.}, cost=0.015, worst=0.015, seen=calls), limit='0.05')
    assert Decimal(report['spent_usd']) <= Decimal('0.05')
    assert report['candidates'][0]['status'] == 'complete' and report['candidates'][1]['status'] == 'capped'
    assert len(calls) == 3 and report['winner'] == PIN.model
    assert 'incomplete' in report['reason']
    # A reply that costs more than its pre-send bound stops the candidate at once.
    over = go(fake({PIN.model: 1., NEXT.model: 1.}, cost=0.02, worst=0.01), limit='5')
    assert [c['status'] for c in over['candidates']] == ['over_estimate', 'over_estimate']
    assert Decimal(over['spent_usd']) == Decimal('0.04') and over['winner'] == PIN.model
    with pytest.raises(ValueError, match=bakeoff.CAP):
        bakeoff.cap({})
    with pytest.raises(ValueError, match=bakeoff.CAP):
        bakeoff.cap({bakeoff.CAP: '0'})
    assert bakeoff.cap({bakeoff.CAP: '20'}) == Decimal('20')


def test_only_a_sealed_winning_report_unlocks_the_fallback():
    won = go(fake({PIN.model: 2 / 3, NEXT.model: 1.}))
    assert won['winner'] == NEXT.model and bakeoff.winner(won) == NEXT.model
    env = {'HF_TRAIN_BASE_MODEL': NEXT.model, 'HF_TRAIN_BASE_REVISION': NEXT.revision}
    assert tervor_base.code_base(env, bakeoff=won) == NEXT
    assert tervor_base.code_base({}, bakeoff=won) == NEXT
    tampered = {**won, 'margin': 0.}
    assert bakeoff.winner(tampered) == PIN.model
    with pytest.raises(tervor_base.NotApproved):
        tervor_base.code_base(env, bakeoff=tampered)
    forged = json.loads(json.dumps(won))
    forged['candidates'][0]['pass_rate'] = 0.
    assert bakeoff.winner(forged) == PIN.model  # seal broken


def test_bakeoff_summary_is_shown_with_the_status_and_registry_record(tmp_path):
    assert bakeoff.summary(None if bakeoff.latest() else None)['winner'] == PIN.model
    report = go(fake({PIN.model: 1., NEXT.model: 1.}))
    path = tmp_path / 'bakeoff.json'
    path.write_text(json.dumps(report))
    assert bakeoff.latest(path) == report
    shown = bakeoff.summary(report)
    assert shown['status'] == 'evaluated' and shown['margin'] == .05 and len(shown['candidates']) == 2
    path.write_text(json.dumps({**report, 'winner': NEXT.model}))
    assert bakeoff.latest(path) is None


def test_bakeoff_never_calls_a_provider_without_the_run_flag(monkeypatch, capsys):
    import httpx
    def refuse(*args, **kwargs):
        raise AssertionError('No network in the summary path')
    monkeypatch.setattr(httpx, 'AsyncClient', refuse)
    monkeypatch.delenv('HF_TOKEN', raising=False)
    assert bakeoff.cli([]) == 0 and json.loads(capsys.readouterr().out)['winner'] == PIN.model
    assert bakeoff.cli(['--run']) == 2
    assert json.loads(capsys.readouterr().out) == {'status': 'not_configured', 'settings': ['HF_TOKEN']}
