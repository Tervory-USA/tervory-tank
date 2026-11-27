"""Remove offline engine deployments before the LiteLLM router is initialized."""
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import sys
import tempfile

import yaml
import engine_runtime


# Tervor on the GPU server (tank/tervor_gpu.py prints these settings from the registry pins).
GPU_URL = 'http://tervor-gpu:8000/v1'   # the relay on this server (ops/servers), never public
_MODEL = re.compile(r'tervor-(?:lite|core|max|code)-(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)-[a-z][a-z0-9_]{0,39}-[0-9]{8}\Z')
_ARTIFACT = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*\Z')
_HEX = {'revision': re.compile(r'[a-f0-9]{40}\Z'), 'sha256': re.compile(r'[a-f0-9]{64}\Z')}


def _pinned(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError('wrong fields')
    if not _ARTIFACT.fullmatch(str(value['artifact'])) or '..' in str(value['artifact']).split('/'):
        raise ValueError('artifact')
    for key, pattern in _HEX.items():
        if not pattern.fullmatch(str(value[key])):
            raise ValueError(key)
    return value


def tervor_rows():
    """One roster row per pinned adapter, generated, never hand-written. Off unless the switch
    is true; a malformed setting serves no adapter (and never stops the paid roster)."""
    if os.environ.get('TERVOR_GPU_SERVING_ENABLED') != 'true':
        return []
    try:
        base = _pinned(json.loads(os.environ.get('TERVOR_GPU_BASE') or 'null'), ('artifact', 'revision', 'sha256'))
        adapters = json.loads(os.environ.get('TERVOR_GPU_ADAPTERS') or '[]')
        if not isinstance(adapters, list):
            raise ValueError('adapters')
        rows, seen = [], set()
        for item in adapters:
            _pinned(item, ('model', 'tenant_id', 'artifact', 'revision', 'sha256'))
            if not _MODEL.fullmatch(str(item['model'])) or item['model'] in seen or item['sha256'] == base['sha256']:
                raise ValueError('model')
            seen.add(item['model'])
            rows.append({'model_name': item['model'],
                         'litellm_params': {'model': 'hosted_vllm/' + item['model'], 'api_base': GPU_URL,
                                            'api_key': 'os.environ/TERVOR_GPU_API_KEY'},
                         'model_info': {'input_cost_per_token': 0, 'output_cost_per_token': 0,
                                        'tervor_serving': {'kind': 'vllm-lora', 'artifact': item['artifact'],
                                                           'sha256': item['sha256'], 'revision': item['revision'],
                                                           'base_sha256': base['sha256'], 'min_replicas': 0}}})
        return rows
    except (ValueError, TypeError, KeyError):
        print('Tervor GPU settings are malformed; no GPU adapter is served', flush=True)
        return []


def latency_groups(rows):
    """Use passive gateway timings only between equally priced replicas."""
    by_name = {}
    for row in rows:
        info = row.get('model_info', {})
        params = row.get('litellm_params', {})
        # Include cache, long-context, and other advertised charge dimensions.
        rates = {key: value for source in (params, info) for key, value in source.items()
                 if 'cost' in key or 'fee' in key or key == 'offpeak'}
        # An optional cache-read discount cannot exceed the quoted input ceiling.
        cached = rates.get('cache_read_input_token_cost')
        if isinstance(cached, (int, float)) and 0 <= cached <= (rates.get('input_cost_per_token') or 0):
            rates.pop('cache_read_input_token_cost')
        by_name.setdefault(row['model_name'], []).append(rates)
    return [{'group_name': name, 'models': [name], 'routing_strategy': 'latency-based-routing'}
            for name, rates in by_name.items()
            if len(rates) > 1 and all(rate == rates[0] for rate in rates)
            and all(isinstance(rates[0].get(key), (int, float)) and rates[0][key] >= 0
                    for key in ('input_cost_per_token', 'output_cost_per_token'))]


def configure(config):
    config = deepcopy(config)
    # Non-serving catalogue metadata never reaches the provider router.
    config.pop("x_unpriced_models", None)
    # DECISION only an explicit shared C1 setting initializes Redis caching.
    settings = config.setdefault('litellm_settings', {})
    settings['cache'] = os.environ.get('ENGINE_C1_ENABLED') == '1'
    if not settings['cache']:
        settings.pop('cache_params', None)
    rows = []
    for row in config.get('model_list', []):
        name = row['model_name']
        if not engine_runtime.available(name):
            continue
        if name in engine_runtime.LOCAL:
            url = engine_runtime.local_url(name)
            row['litellm_params']['api_base'] = url if url.endswith('/v1') else url + '/v1'
        rows.append(row)
    names = {row['model_name'] for row in rows}
    rows += [row for row in tervor_rows() if row['model_name'] not in names]
    config['model_list'] = rows
    if os.environ.get('ENGINE_ROUTER_LATENCY_ENABLED') == 'true':
        groups = latency_groups(rows)
        if groups:
            config.setdefault('router_settings', {}).setdefault('routing_groups', []).extend(groups)
    # Retain the disabled model's fallback key so an older caller falls through
    # to an existing hosted seat. No attempt ever reaches an offline local host.
    for section in ('litellm_settings', 'router_settings'):
        settings = config.get(section, {})
        for key in ('fallbacks', 'context_window_fallbacks', 'content_policy_fallbacks'):
            if key in settings:
                settings[key] = [{name: [m for m in targets if engine_runtime.available(m)]}
                                 for chain in settings[key] for name, targets in chain.items()]
    # The HTTP proxy validates model names before router fallbacks run. Hidden
    # aliases let old local requests reach the next configured serving rung
    # without advertising an offline model or probing its absent service.
    names = {row['model_name'] for row in rows}
    chains = {name: targets for section in ('litellm_settings', 'router_settings')
              for chain in config.get(section, {}).get('fallbacks', []) for name, targets in chain.items()}
    for name in engine_runtime.LOCAL:
        if not engine_runtime.available(name):
            target = next((model for model in chains.get(name, []) if model in names), None)
            if target:
                config.setdefault('router_settings', {}).setdefault('model_group_alias', {})[name] = {
                    'model': target, 'hidden': True}
    return config


def main(args):
    args = list(args)
    index = args.index('--config') + 1
    config = configure(yaml.safe_load(Path(args[index]).read_text()))
    # Baked-in config contains environment references, not resolved credentials.
    with tempfile.NamedTemporaryFile(mode='w', prefix='litellm-engine-', suffix='.yaml', delete=False) as file:
        yaml.safe_dump(config, file, sort_keys=False)
        args[index] = file.name
    # The generated YAML is outside /app; preserve imports for its baked-in
    # callback and for spawned proxy workers without copying application code.
    app = str(Path(__file__).resolve().parent)
    os.environ['PYTHONPATH'] = os.pathsep.join(filter(None, (app, os.environ.get('PYTHONPATH'))))
    print(engine_runtime.local_status(), flush=True)
    # Match the pinned upstream entrypoint, including its optional tracing hook.
    command = ['litellm', *args]
    if os.environ.get('USE_DDTRACE', '').lower() == 'true':
        os.environ['DD_TRACE_OPENAI_ENABLED'] = 'False'
        command = ['ddtrace-run', *command]
    os.execvp(command[0], command)


if __name__ == '__main__':
    main(sys.argv[1:])
