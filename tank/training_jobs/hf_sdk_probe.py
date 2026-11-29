"""Exercise the actual installed SDK and launcher with HTTP fully faked."""
import asyncio
import importlib.util
import json
import os
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import huggingface_hub
from hf_test_network import install

assert huggingface_hub.__version__ == '1.7.2'
root = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('actual_training_launcher',root/'tank/training_jobs/run.py')
gpu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gpu)
os.environ.update(TANK_REGION='za',HF_ORG='placeholder-org',HF_TOKEN='placeholder',HF_TRAIN_MAX_USD='50',HF_TRAIN_BASE_MODEL='fixture/training-base',HF_TRAIN_BASE_REVISION='a'*40)
with TemporaryDirectory() as directory:
    events_path = Path(directory) / 'requests.jsonl'
    install(events_path)
    result = asyncio.run(gpu.run(SimpleNamespace(agent='zenas', receipt=None, job_id='', minutes=120,
                                                 submit=False, day='2026-11-06')))
    assert result['status'] == 'ready' and result['hardware'] == 'a10g-small'
    assert result['cost_usd'] == Decimal('2.4')
    assert [json.loads(line) for line in events_path.read_text().splitlines()] == [
        {'sdk': '1.7.2', 'method': 'GET', 'path': '/api/jobs/hardware'}
    ]
print('Jobs SDK hardware discovery and launcher dry run passed')
