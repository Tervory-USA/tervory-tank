"""Bounded, per-binding single-flight reuse of zero-cost pure-code answers."""
import asyncio
from collections import OrderedDict
from copy import deepcopy
import hashlib
import json

PURE = frozenset({'base.extract', 'base.business_data'})
TRACE = frozenset({'_base_record_id', '_base_brain_task', '_base_brain_free'})


class CodeMemo:
    def __init__(self, tenant, versions, *, preview=False, capacity=256):
        self.tenant, self.versions, self.preview, self.capacity = str(tenant), versions, preview, capacity
        self.answers = OrderedDict()
        self.lock = asyncio.Lock()
        self.hits = 0

    async def call(self, skill, payload, invoke):
        if self.preview or skill not in PURE or not self.versions.get(skill, '').split('.')[0].isdigit() or int(self.versions[skill].split('.')[0]) < 2:
            return await invoke()
        semantic = {key: value for key, value in payload.items() if key not in TRACE}
        key = hashlib.sha256(json.dumps([self.tenant, skill, self.versions[skill], semantic],
            sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).digest()
        async with self.lock:
            if key in self.answers:
                self.hits += 1
                result = deepcopy(self.answers.pop(key))
                self.answers[key] = deepcopy(result)
                original = result.pop('_ledger_id', None)
                result.pop('_receipt', None)
                return {**result, '_cache_hit': True, '_cache_source_ledger_id': original, '_cost_usd': 0}
            result = await invoke()
            # Missing/unknown prices or model-backed versions must never be
            # relabelled free. A hit retains provenance, never a second charge.
            if result.get('_cost_usd') == 0:
                self.answers[key] = deepcopy(result)
                if len(self.answers) > self.capacity:
                    self.answers.popitem(last=False)
            return result
