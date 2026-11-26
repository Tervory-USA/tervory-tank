"""Real CPU training proof; the public test-only model is never a serving default."""
import argparse
import json
import math
import os
from pathlib import Path
import sys

SOURCE = 'hf-internal-testing/tiny-random-LlamaForCausalLM'
REVISION = '9fb191250dd56d0ba7ec9785a025ed29c03d5998'
LICENCE = 'unknown; source publishes no licence tag; counsel decides'


def download(destination):
    from huggingface_hub import snapshot_download
    snapshot_download(SOURCE, revision=REVISION, local_dir=destination, allow_patterns=[
        'config.json', 'tokenizer*', 'special_tokens_map.json', 'generation_config.json',
        'model.safetensors', 'pytorch_model.bin'])


def prove(source, output):
    os.environ.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1')
    import torch
    from peft import PeftModel
    from safetensors.torch import load_file
    from transformers import AutoModelForCausalLM, AutoTokenizer
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from tank.training_jobs.train import fit
    torch.set_num_threads(2)
    tokenizer = AutoTokenizer.from_pretrained(source, local_files_only=True)
    tokenizer.pad_token = tokenizer.eos_token
    rows = [{'prompt': f'Fixture {i}: extract total. ', 'completion': str(i),
             'source': 'synthetic CI fixture', 'provider': 'Tervory', 'licence': 'counsel pending'} for i in range(6)]
    trainer, metrics = fit(str(source), REVISION, rows[:4], rows[4:], output_dir=str(output),
                           max_length=32, max_steps=1, use_cpu=True, tokenizer=tokenizer)
    assert trainer.state.global_step == 1
    assert math.isfinite(metrics['eval_loss'])
    weights = load_file(output / 'adapter_model.safetensors')
    assert all(torch.isfinite(value).all() for value in weights.values())
    assert any('lora_B' in name and value.abs().sum() > 0 for name, value in weights.items())
    base = AutoModelForCausalLM.from_pretrained(source, local_files_only=True)
    restored = PeftModel.from_pretrained(base, output, local_files_only=True)
    with torch.inference_mode():
        assert torch.isfinite(restored(**tokenizer('Fixture total', return_tensors='pt')).logits).all()
    print(json.dumps({'status': 'passed', 'optimizer_steps': 1, 'adapter_reloaded': True,
        'validation_loss': metrics['eval_loss'], 'source': SOURCE, 'revision': REVISION,
        'licence': LICENCE, 'provider_cost_usd': 0}))


def standin_qwen3_5(destination, tokenizer):
    """A tiny random checkpoint with Qwen3.8-27B's architecture (qwen3_5, vision + text)."""
    import torch
    from transformers import Qwen3_5Config, Qwen3_5ForConditionalGeneration
    torch.manual_seed(0)
    text = dict(hidden_size=64, intermediate_size=128, num_hidden_layers=4, num_attention_heads=4,
        num_key_value_heads=2, head_dim=16, full_attention_interval=4,
        layer_types=['linear_attention'] * 3 + ['full_attention'], linear_num_key_heads=2,
        linear_num_value_heads=4, linear_key_head_dim=16, linear_value_head_dim=16, linear_conv_kernel_dim=4,
        vocab_size=len(tokenizer), max_position_embeddings=256, attn_output_gate=True, partial_rotary_factor=.25,
        rope_parameters={'mrope_interleaved': True, 'mrope_section': [1, 1, 0], 'partial_rotary_factor': .25,
                         'rope_theta': 10000, 'rope_type': 'default'}, tie_word_embeddings=False, mtp_num_hidden_layers=0)
    vision = dict(depth=1, hidden_size=32, intermediate_size=64, num_heads=2, out_hidden_size=64, patch_size=4,
                  spatial_merge_size=2, temporal_patch_size=2, in_channels=3, num_position_embeddings=64)
    model = Qwen3_5ForConditionalGeneration(Qwen3_5Config(text_config=text, vision_config=vision,
                                                          tie_word_embeddings=False))
    model.save_pretrained(destination)
    tokenizer.save_pretrained(destination)
    return model


def prove_qwen3_5(source, output):
    """The Tervor Code base path on a same-architecture stand-in: text-only load, LoRA, reload."""
    os.environ.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1')
    import torch
    from peft import PeftModel
    from safetensors.torch import load_file
    from transformers import AutoTokenizer
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from tank.training_jobs.train import fit, load_text_model
    torch.set_num_threads(2)
    tokenizer = AutoTokenizer.from_pretrained(source, local_files_only=True)
    tokenizer.pad_token = tokenizer.eos_token
    standin = output.parent / (output.name + '-standin-base')
    full = standin_qwen3_5(standin, tokenizer)
    assert json.loads((standin / 'config.json').read_text())['architectures'] == ['Qwen3_5ForConditionalGeneration']
    text, _ = load_text_model(str(standin), REVISION, use_cpu=True)
    assert type(text).__name__ == 'Qwen3_5ForCausalLM'
    assert not any('visual' in name for name, _ in text.named_modules())
    ids = tokenizer('Fixture total', return_tensors='pt')['input_ids']
    with torch.inference_mode():
        assert torch.allclose(full.eval()(input_ids=ids).logits, text.eval()(input_ids=ids).logits, atol=1e-5)
    rows = [{'prompt': f'Fixture {i}: extract total. ', 'completion': str(i)} for i in range(6)]
    trainer, metrics = fit(str(standin), REVISION, rows[:4], rows[4:], output_dir=str(output),
                           max_length=32, max_steps=1, use_cpu=True, tokenizer=tokenizer)
    assert trainer.state.global_step == 1 and math.isfinite(metrics['eval_loss'])
    weights = load_file(output / 'adapter_model.safetensors')
    assert weights and not any('visual' in name for name in weights)
    assert all(torch.isfinite(value).all() for value in weights.values())
    assert any('lora_B' in name and value.abs().sum() > 0 for name, value in weights.items())
    base, _ = load_text_model(str(standin), REVISION, use_cpu=True)
    restored = PeftModel.from_pretrained(base, output, local_files_only=True)
    with torch.inference_mode():
        assert torch.isfinite(restored(input_ids=ids).logits).all()
    print(json.dumps({'status': 'passed', 'architecture': 'qwen3_5', 'loaded_as': 'Qwen3_5ForCausalLM',
        'vision_tower_loaded': False, 'optimizer_steps': 1, 'adapter_reloaded': True,
        'adapter_tensors': len(weights), 'validation_loss': metrics['eval_loss'], 'provider_cost_usd': 0}))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('operation', choices=('download', 'prove', 'prove-qwen3_5'))
    parser.add_argument('source', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.operation == 'download':
        download(args.source)
    else:
        if args.output is None:
            parser.error('--output is required for the proof')
        (prove_qwen3_5 if args.operation == 'prove-qwen3_5' else prove)(args.source, args.output)
