"""Tervor on the GPU server: registry pins -> generated LiteLLM rows -> Tank registration.

The adapter is served by the fake OpenAI-compatible vLLM in tests/fake_vllm.py, hot-loaded by
the GPU server's own adapter manager (ops/servers/gpu/tervor_vllm.py) after its sha256 check.
The fake LiteLLM here forwards a generated row's calls to that server exactly as the row says
(hosted_vllm/<model>, the GPU key), so the gold evaluation really runs on the loaded adapter.
"""
import importlib.util
import json
import sys
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

import engine_quality
import tervor_eval
import tervor_gpu
import tervor_registry
import tervor_serving
from fake_vllm import FakeVllm
from test_tank_tenant_boundaries import boundary as _boundary
from test_engine_ladder import setup_engine
from test_tervor_registry import sample
from test_tervor_eval import gold_set
from tervor_neutrality_fixtures import clear_base, report_for

boundary = _boundary
ROOT = Path(__file__).resolve().parents[1]
# The founder-approved Tervor Code base (tervor_base); the GPU server pins only that.
BASE_REPO, BASE_REV, BASE_SHA = 'Qwen/Qwen3.8-27B', '37561816e66b5b9153b1b64c10968c18c1e6f4a0', 'b' * 64
CARD = {'source': 'fixture/model', 'licence': 'fixture licence', 'base': BASE_REPO, 'base_revision': BASE_REV}


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


engine_config = _load('litellm_engine_config_gpu', ROOT / 'litellm/engine_config.py')
node = _load('tervor_vllm_node', ROOT / 'ops/servers/gpu/tervor_vllm.py')


def gpu_settings(monkeypatch, values: dict, *, enabled=True):
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv('TERVOR_GPU_API_KEY', 'fixture-key')
    if enabled:
        monkeypatch.setenv('TERVOR_GPU_SERVING_ENABLED', 'true')
    else:
        monkeypatch.delenv('TERVOR_GPU_SERVING_ENABLED', raising=False)


def adapter_dir(root: Path, marker: str) -> Path:
    path = root / f'download-{marker}'
    path.mkdir(parents=True)
    (path / 'adapter_config.json').write_text(json.dumps({'r': 16, 'base_model_name_or_path': BASE_REPO}))
    (path / 'adapter_model.safetensors').write_bytes(marker.encode() * 128)
    return path


def test_rows_are_generated_only_when_switched_on_and_well_formed(monkeypatch):
    adapters = [{'model': 'tervor-lite-1.0-zenas-20261107', 'tenant_id': 't', 'artifact': 'o/zenas',
                 'revision': '3' * 40, 'sha256': 'c' * 64}]
    values = {'TERVOR_GPU_BASE': json.dumps({'artifact': BASE_REPO, 'revision': BASE_REV, 'sha256': BASE_SHA}),
              'TERVOR_GPU_ADAPTERS': json.dumps(adapters)}
    gpu_settings(monkeypatch, values, enabled=False)
    assert engine_config.tervor_rows() == [], 'off by default, whatever the other settings say'
    assert engine_config.configure({'model_list': []})['model_list'] == []
    monkeypatch.setenv('TERVOR_GPU_SERVING_ENABLED', 'true')
    rows = engine_config.tervor_rows()
    assert [r['model_name'] for r in rows] == ['tervor-lite-1.0-zenas-20261107']
    assert rows[0]['litellm_params'] == {'model': 'hosted_vllm/tervor-lite-1.0-zenas-20261107',
                                         'api_base': 'http://tervor-gpu:8000/v1',
                                         'api_key': 'os.environ/TERVOR_GPU_API_KEY'}, 'a reference, never the key'
    assert rows[0]['model_info']['tervor_serving'] == tervor_gpu.serving_spec(adapters[0], {'sha256': BASE_SHA})
    hand_written = {'model_list': [{'model_name': 'tervor-lite-1.0-zenas-20261107', 'litellm_params': {'model': 'x'}}]}
    assert engine_config.configure(hand_written)['model_list'] == hand_written['model_list'], 'no duplicate names'
    for bad in ([{**adapters[0], 'sha256': BASE_SHA}], [{**adapters[0], 'model': 'gpt-4o'}], adapters * 2, {}):
        monkeypatch.setenv('TERVOR_GPU_ADAPTERS', json.dumps(bad))
        assert engine_config.tervor_rows() == [], bad
    monkeypatch.setenv('TERVOR_GPU_ADAPTERS', json.dumps(adapters))
    monkeypatch.setenv('TERVOR_GPU_BASE', 'not json')
    assert engine_config.tervor_rows() == []


def test_vllm_lora_spec_must_name_its_revision_and_base():
    spec = dict(kind='vllm-lora', artifact='o/n', sha256='c' * 64, revision='3' * 40, base_sha256=BASE_SHA)
    assert tervor_serving.Serving(**spec).declared() == {**spec, 'min_replicas': 0}
    for bad in ({**spec, 'revision': None}, {**spec, 'base_sha256': None}, {**spec, 'base_sha256': 'c' * 64},
                {**spec, 'kind': 'gguf'}):
        with pytest.raises(ValidationError):
            tervor_serving.Serving(**{k: v for k, v in bad.items() if v is not None})
    for name in ('org/name', 'Org-1/name_2.v3'):
        assert tervor_gpu.artifact_name(name), name
    for name in ('org', 'org/name/extra', '../name', 'org/..', '.org/name', 'org/', 'org/na me', '0' * 5000, None):
        assert not tervor_gpu.artifact_name(name), name
    gguf = tervor_serving.Serving(kind='gguf', artifact='private/a.gguf', sha256='d' * 64)
    assert gguf.declared() == {'kind': 'gguf', 'artifact': 'private/a.gguf', 'sha256': 'd' * 64, 'min_replicas': 0}


@pytest.mark.asyncio
async def test_pinned_adapter_hot_loads_evaluates_and_registers_only_when_everything_matches(
        boundary, monkeypatch, tmp_path):
    b = boundary
    req = await setup_engine(b, monkeypatch)
    req = req.model_copy(update={'task_type': 'zenas.classify'})
    async with b.pool.acquire() as conn:
        await conn.execute("UPDATE tank.policy SET task_type='zenas.classify' WHERE task_type='engine.classify'")
    gold = gold_set(req.tenant_id)
    for case in gold['cases']:
        case.update(task_type=req.task_type, expected='billing')
    gold['sha256'] = tervor_registry.digest(gold['cases'])
    model = sample(data_hashes=[gold['sha256']], rung='own-trained', model_card=CARD)
    other_base = sample(version='tervor-lite-1.1', data_hashes=[gold['sha256']], rung='own-trained',
                        model_card={**CARD, 'base': 'fixture-org/other-base'})
    local = sample(version='tervor-lite-1.2', data_hashes=[gold['sha256']], rung='local', model_card=CARD)
    download = adapter_dir(tmp_path, 'zenas')
    sha = tervor_gpu.artifact_sha256(download)
    assert sha == node.artifact_sha256(download)
    pin_args = ('fixture-org/zenas-adapter', '3' * 40, sha)
    async with b.pool.acquire() as conn:
        for item in (model, other_base, local):
            await clear_base(conn, req.tenant_id, item)
            await tervor_registry.register(conn, req.tenant_id, item)
        with pytest.raises(ValueError, match='not pinned a base'):
            await tervor_gpu.pin(conn, req.tenant_id, model['id'], *pin_args)
        # Only the founder-approved Tervor Code base, at its recorded commit, can be the GPU base.
        for artifact, revision in (('fixture-org/base', '1' * 40), (BASE_REPO, '1' * 40),
                                   ('Qwen/Qwen3-Coder-Next', 'a7fbcb5c0e12d62a448eaa0e260346bf5dcc0feb')):
            with pytest.raises(ValueError, match='founder-approved|pinned to their recorded|bake-off'):
                await tervor_gpu.pin_base(conn, artifact, revision, BASE_SHA)
        assert await tervor_gpu.base(conn) is None
        await tervor_gpu.pin_base(conn, BASE_REPO, BASE_REV, BASE_SHA)
        with pytest.raises(ValueError, match='different base'):
            await tervor_gpu.pin(conn, req.tenant_id, other_base['id'], *pin_args)
        with pytest.raises(ValueError, match='own-trained'):
            await tervor_gpu.pin(conn, req.tenant_id, local['id'], *pin_args)
        with pytest.raises(ValueError, match='not registered'):
            await tervor_gpu.pin(conn, b.tenants[1], model['id'], *pin_args)
        with pytest.raises(ValueError, match='Revision'):
            await tervor_gpu.pin(conn, req.tenant_id, model['id'], 'fixture-org/zenas-adapter', 'main', sha)
        first = await tervor_gpu.pin(conn, req.tenant_id, model['id'], *pin_args)
        assert await tervor_gpu.pin(conn, req.tenant_id, model['id'], *pin_args) == first, 'idempotent'
        with pytest.raises(ValueError, match='already pinned'):
            await tervor_gpu.pin(conn, req.tenant_id, model['id'], 'fixture-org/zenas-adapter', '3' * 40, 'e' * 64)
        printed = await tervor_gpu.settings(conn, [req.tenant_id])
        assert json.loads(printed['TERVOR_GPU_DRAFT']) == {}
        assert [a['model'] for a in json.loads(printed['TERVOR_GPU_ADAPTERS'])] == [model['id']]
        assert json.loads((await tervor_gpu.settings(conn, [b.tenants[1]]))['TERVOR_GPU_ADAPTERS']) == []

    # The GPU server: its adapter manager checks the sha256 and hot-loads into vLLM (the fake).
    vllm = FakeVllm(tmp_path / 'artifacts', key='fixture-key')
    try:
        root = tmp_path / 'artifacts'
        def fetched(artifact, revision, target, token):
            assert (artifact, revision) == pin_args[:2]
            for file in download.iterdir():
                (target / file.name).write_bytes(file.read_bytes())
        manager = node.Manager(node.Vllm(vllm.url, 'fixture-key'), root,
                               node.adapters_of({'TERVOR_GPU_BASE': printed['TERVOR_GPU_BASE'],
                                                 'TERVOR_GPU_ADAPTERS': printed['TERVOR_GPU_ADAPTERS']}),
                               download=fetched)
        assert manager.reconcile()['ready'] and vllm.adapters == {model['id']: str(root / sha)}

        # LiteLLM: rows generated from the printed settings, read back through Tank's roster shape.
        gpu_settings(monkeypatch, printed, enabled=False)
        monkeypatch.setenv('TERVOR_GPU_SERVING_ENABLED', 'true')
        rows = engine_config.tervor_rows()
        served = [b.tank._roster_row(row) for row in rows]
        assert served[0]['model_info']['tervor_serving'] == rows[0]['model_info']['tervor_serving']
        roster = await b.tank._roster_models()
        declared = {'rows': served}
        async def models():
            return [*roster, *declared['rows']]
        monkeypatch.setattr(b.tank, '_roster_models', models)
        original = httpx.AsyncClient
        gpu_rows = {row['model_name']: row['litellm_params'] for row in rows}
        sent = []
        async def litellm(request):
            data = json.loads(request.content)
            if data['model'] in gpu_rows:
                params = gpu_rows[data['model']]
                assert params['api_key'] == 'os.environ/TERVOR_GPU_API_KEY'
                sent.append(request)
                async with original(trust_env=False, timeout=30) as client:
                    answer = await client.post(vllm.url + request.url.path,
                        headers={'Authorization': 'Bearer fixture-key'},
                        json={**data, 'model': params['model'].removeprefix('hosted_vllm/')})
                if answer.status_code != 200:
                    return httpx.Response(answer.status_code, json=answer.json())
                return httpx.Response(200, headers={'x-litellm-response-cost': '0',
                    'x-litellm-model-group': data['model']}, json=answer.json())
            return httpx.Response(200, headers={'x-litellm-response-cost': '0', 'x-litellm-model-group': data['model']},
                json={'choices': [{'message': {'content': 'billing'}}], 'usage': {'prompt_tokens': 20, 'completion_tokens': 1}})
        monkeypatch.setattr(b.tank.httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(litellm), **kw))
        async def quality(rt, request, policy, candidate, messages, expected, actual, caller=None):
            assert actual == expected == 'billing'
            return dict(passed=True, scores=dict.fromkeys(tervor_eval.METRICS, 1.), cost_usd=0., ledger_ids=[],
                judge='fixture', revision=engine_quality.revision(request.task_type))
        monkeypatch.setattr(engine_quality, 'assess', quality)
        assert (await b.tank.run_route(req)).model == 'local'
        async with b.pool.acquire() as conn:
            await report_for(conn, req.tenant_id, model['id'], sha, b.tank.box_region())
        report = await tervor_eval.evaluate(b.tank, req, model['id'], gold)
        assert report['eligible'] and report['artifact_sha256'] == sha
        answered = [c for c in vllm.calls if c[1] == sent[-1].url.path]  # the path Tank called
        assert answered and all(c[2]['model'] == model['id'] for c in answered), 'the adapter answered the gold set'

        serving = rows[0]['model_info']['tervor_serving']
        body = dict(tenant_id=str(req.tenant_id), task_type=req.task_type, model=model['id'], checkpoint=sha,
                    serving=serving)
        headers = b.native_headers('founder-fixture', 'org_admin')
        monkeypatch.setenv('TERVOR_SERVING_ENABLED', 'true')
        monkeypatch.delenv('TERVOR_GPU_SERVING_ENABLED')
        response = await b.client.post('/v1/engine/candidates', json=body, headers=headers)
        assert response.status_code == 409 and 'TERVOR_GPU_SERVING_ENABLED' in response.text
        monkeypatch.setenv('TERVOR_GPU_SERVING_ENABLED', 'true')
        # A roster spec that is not the registry pin (another digest, or another base) is refused.
        for change in ({'sha256': 'e' * 64}, {'base_sha256': 'f' * 64}, {'revision': '9' * 40}):
            forged = {**serving, **change}
            declared['rows'] = [{**served[0], 'model_info': {**served[0]['model_info'], 'tervor_serving': forged}}]
            response = await b.client.post('/v1/engine/candidates', headers=headers,
                                           json={**body, 'checkpoint': forged['sha256'], 'serving': forged})
            assert response.status_code == 422, change
        declared['rows'] = served
        response = await b.client.post('/v1/engine/candidates', headers=headers,
                                       json={**body, 'serving': {**serving, 'revision': '9' * 40}})
        assert response.status_code == 422, 'the request must equal the roster declaration'
        async with b.pool.acquire() as conn:
            assert await conn.fetchval('SELECT count(*) FROM tank.engine_candidates WHERE model=$1', model['id']) == 0
        response = await b.client.post('/v1/engine/candidates', json=body, headers=headers)
        assert response.status_code == 200 and response.json()['state'] == 'candidate'
        candidate = [{'model': model['id'], 'checkpoint': sha}]
        assert await tervor_serving.pinned_candidates(b.tank, candidate, tenant=req.tenant_id) == candidate
        assert await tervor_serving.pinned_candidates(b.tank, candidate, tenant=b.tenants[1]) == [], 'no report there'
        monkeypatch.delenv('TERVOR_GPU_SERVING_ENABLED')
        assert await tervor_serving.pinned_candidates(b.tank, candidate, tenant=req.tenant_id) == [], 'off again: no GPU candidate'

        # Unpinned on the GPU server: unloaded, and vLLM no longer answers for it.
        manager.adapters = []
        assert manager.reconcile()['loaded'] == [] and vllm.adapters == {}
        gone = await litellm(sent[-1])  # Tank's last call to the adapter, sent again
        assert gone.status_code == 404
    finally:
        vllm.close()
