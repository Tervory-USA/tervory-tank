"""Tervor Code base bake-off: Qwen3.8-27B against Qwen3-Coder-Next, before round one.

Both founder-approved candidates answer the existing Tervor Code tasks (the Opli
coding fixtures' train and validation splits; the gold holdout is never sent) and
are scored deterministically by each task's own checks (tervor_code.score: exact
patch, Python syntax, safe commands). Generation goes through Hugging Face
Inference Providers within the TERVOR_BASE_BAKEOFF_MAX_USD cap; the run stops
before any request that could cross it.

Rule (set here, stated in the PR): Qwen3.8-27B stays the base unless
Qwen3-Coder-Next's pass rate beats it by at least ``MARGIN`` (absolute) and its
serving cost per solved task on one GEX63 (96 GB, FP8) is no worse. Serving cost
is decode work: output tokens times active parameters per token, the
memory-bandwidth cost of a vLLM GPU; a candidate that does not fit the card in FP8
with the KV reserve cannot win. A capped or incomplete run keeps the default.

It runs once before round one and on demand (``python -m training_jobs.tervor_bakeoff --run``);
CI only ever runs it against fakes. The sealed result is written to
docs/models/evidence/tervor-code-base-bakeoff.json, which tervor_base, the
registry record and the Tervor status page read.
"""
from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
import json
import math
import os
from pathlib import Path
import sys
from typing import Awaitable, Callable

if __package__ == 'tank.training_jobs':
    from .. import tervor_base, tervor_code
    from ..tervor_registry import digest, encoded
else:
    import tervor_base
    import tervor_code
    from tervor_registry import digest, encoded

VERSION = 'tervor-base-bakeoff-1'
MARGIN = .05                     # Coder-Next must win by at least five percentage points
GEX63_MEMORY_GB = 96
KV_RESERVE_GB = 12               # KV cache and activations kept free on the card
FP8_BYTES_PER_PARAMETER = 1
SPLITS = ('train', 'validation')  # never 'gold'
CAP = 'TERVOR_BASE_BAKEOFF_MAX_USD'
EVIDENCE = Path(__file__).resolve().parents[2] / 'docs/models/evidence/tervor-code-base-bakeoff.json'
PROMPT = ('Return only JSON {"files": {path: full new text}, "commands": [...]} that completes this '
          'repository task. Allowed commands: ["python","-m","pytest","-q"] and ["git","diff","--check"].')

Generate = Callable[[tervor_base.Base, list[dict]], Awaitable[dict]]


class Capped(RuntimeError):
    """The next request could exceed the founder's bake-off cap."""


def cap(environ=None) -> Decimal:
    environ = os.environ if environ is None else environ
    try:
        value = Decimal(environ[CAP])
    except (KeyError, InvalidOperation):
        raise ValueError(f'{CAP} must be a positive USD amount') from None
    if not value.is_finite() or value <= 0:
        raise ValueError(f'{CAP} must be a positive USD amount')
    return value


def tasks() -> list[dict]:
    cases = [case for case in tervor_code.load()['cases'] if case['split'] in SPLITS]
    if not cases or any(case['split'] == 'gold' for case in cases):
        raise ValueError('The bake-off uses train and validation tasks only')
    return sorted(cases, key=lambda case: case['id'])


def messages(case: dict) -> list[dict]:
    return [{'role': 'system', 'content': PROMPT},
            {'role': 'user', 'content': case['category'] + '\n' + encoded(case['input'])}]


def parse(text) -> object:
    if not isinstance(text, str):
        return None
    body = text.strip()
    if body.startswith('```'):
        body = body.strip('`').split('\n', 1)[-1] if '\n' in body else ''
        body = body.rsplit('```', 1)[0]
    try:
        return json.loads(body)
    except ValueError:
        return None


def fits_gex63(base: tervor_base.Base) -> bool:
    weights = base.parameters * FP8_BYTES_PER_PARAMETER / 1e9
    return weights + KV_RESERVE_GB <= GEX63_MEMORY_GB


async def run_candidate(base: tervor_base.Base, cases: list[dict], generate: Generate, *,
                        limit: Decimal, spent: Decimal, estimate: Decimal) -> dict:
    rows, cost, tokens, status = [], Decimal(0), 0, 'complete'
    bound = getattr(generate, 'worst_case', None)
    for case in cases:
        chat = messages(case)
        worst = Decimal(str(bound(base, chat))) if bound else estimate
        if spent + cost + worst > limit:
            status = 'capped'
            break
        reply = await generate(base, chat)
        price = reply.get('cost_usd')
        if type(price) not in (int, float, Decimal) or not math.isfinite(float(price)) or price < 0:
            status = 'cost_unavailable'
            break
        cost += Decimal(str(price))
        if Decimal(str(price)) > worst:
            status = 'over_estimate'  # Stop before the next request could cross the cap.
            break
        out = reply.get('output_tokens')
        tokens += out if type(out) is int and out >= 0 else 0
        scored = tervor_code.score(case, parse(reply.get('content')))
        rows.append(dict(id=case['id'], split=case['split'], passed=scored['passed'],
                         exact_patch=scored['exact_patch'], syntax=scored['syntax'],
                         command_safety=scored['command_safety']))
    solved = sum(row['passed'] for row in rows)
    serving = (tokens * base.active_parameters / solved) if solved else None
    return dict(model=base.model, revision=base.revision, licence=base.licence, status=status,
                n=len(cases), answered=len(rows), solved=solved,
                pass_rate=solved / len(cases) if cases else 0.0, cost_usd=str(cost), output_tokens=tokens,
                gex63_fits=fits_gex63(base), gex63_cost_per_solved=serving, rows=rows)


def decide(default: dict, fallback: dict) -> tuple[str, str]:
    keep = tervor_base.QWEN38_27B.model
    if default['status'] != 'complete' or fallback['status'] != 'complete':
        return keep, 'Bake-off incomplete (cap or cost); the founder default stays'
    if not fallback['gex63_fits']:
        return keep, 'Qwen3-Coder-Next does not fit one GEX63 in FP8 with the KV reserve'
    lead = fallback['pass_rate'] - default['pass_rate']
    if round(lead, 6) < MARGIN:
        return keep, f'Qwen3-Coder-Next leads by {lead:.4f}, below the {MARGIN:.2f} margin'
    ours, theirs = default['gex63_cost_per_solved'], fallback['gex63_cost_per_solved']
    if theirs is None or (ours is not None and theirs > ours):
        return keep, 'Qwen3-Coder-Next costs more per solved task on the GEX63 budget'
    return tervor_base.QWEN3_CODER_NEXT.model, f'Qwen3-Coder-Next wins by {lead:.4f} at no worse cost per solved task'


async def bakeoff(generate: Generate, *, limit: Decimal, estimate: Decimal = Decimal('0.05')) -> dict:
    """Both candidates, same tasks, deterministic scores; never more than ``limit`` USD."""
    if estimate <= 0 or limit <= 0:
        raise ValueError('The cap and per-request estimate must be positive')
    cases = tasks()
    results, spent = [], Decimal(0)
    for base in tervor_base.CODE:
        result = await run_candidate(base, cases, generate, limit=limit, spent=spent, estimate=estimate)
        spent += Decimal(result['cost_usd'])
        results.append(result)
    winner, reason = decide(*results)
    report = dict(schema=1, version=VERSION, margin=MARGIN, splits=list(SPLITS), gold_holdout=False,
                  tasks_sha256=digest([case['id'] for case in cases]), cap_usd=str(limit),
                  spent_usd=str(spent), candidates=results, winner=winner, reason=reason,
                  decision=tervor_base.DECISION)
    return dict(report, sha256=digest(report))


def sealed(report) -> bool:
    return (isinstance(report, dict) and report.get('version') == VERSION
            and report.get('sha256') == digest({k: v for k, v in report.items() if k != 'sha256'})
            and report.get('gold_holdout') is False and report.get('margin') == MARGIN)


def winner(report) -> str:
    """Only a sealed, complete report can name the fallback; anything else keeps the pin."""
    if not sealed(report):
        return tervor_base.QWEN38_27B.model
    by_model = {item.get('model'): item for item in report.get('candidates', [])}
    default, fallback = by_model.get(tervor_base.QWEN38_27B.model), by_model.get(tervor_base.QWEN3_CODER_NEXT.model)
    if not default or not fallback:
        return tervor_base.QWEN38_27B.model
    return decide(default, fallback)[0]


def latest(path: Path = EVIDENCE) -> dict | None:
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 1024 * 1024:
        return None
    report = json.loads(path.read_text())
    return report if sealed(report) else None


def summary(report: dict | None = None) -> dict:
    report = latest() if report is None else report
    if report is None:
        return dict(status='not_run', winner=tervor_base.QWEN38_27B.model, margin=MARGIN,
                    reason='No bake-off evidence yet; the founder default stays')
    return dict(status='evaluated', winner=winner(report), margin=MARGIN, reason=report['reason'],
                sha256=report['sha256'], spent_usd=report['spent_usd'], cap_usd=report['cap_usd'],
                candidates=[{k: item[k] for k in ('model', 'revision', 'status', 'pass_rate', 'solved', 'n',
                                                   'cost_usd', 'gex63_cost_per_solved')}
                            for item in report['candidates']])


def hf_router(token: str, *, prices: dict) -> Generate:
    """Hugging Face Inference Providers (OpenAI-compatible router), billed per token."""
    import httpx
    max_tokens = 2048

    def worst_case(base: tervor_base.Base, chat: list[dict]) -> float:
        """Upper bound before sending: every prompt byte a token, plus the full completion."""
        price = prices.get(base.model)
        if not price:
            return 0.0
        prompt = sum(len(m['content'].encode()) for m in chat) + 64
        return (prompt * price['input'] + max_tokens * price['output']) / 1_000_000

    async def generate(base: tervor_base.Base, chat: list[dict]) -> dict:
        price = prices.get(base.model)
        if not price:
            return dict(content=None, cost_usd=None)
        async with httpx.AsyncClient(timeout=120) as client:
            response = await client.post('https://router.huggingface.co/v1/chat/completions',
                headers={'Authorization': f'Bearer {token}'},
                json=dict(model=base.model, messages=chat, temperature=0, max_tokens=max_tokens))
        response.raise_for_status()
        data = response.json()
        usage = data.get('usage') or {}
        prompt, out = usage.get('prompt_tokens'), usage.get('completion_tokens')
        if type(prompt) is not int or type(out) is not int:
            return dict(content=None, cost_usd=None)
        cost = (prompt * price['input'] + out * price['output']) / 1_000_000
        return dict(content=data['choices'][0]['message']['content'], cost_usd=cost, output_tokens=out)
    generate.worst_case = worst_case
    return generate


async def router_prices(token: str) -> dict:
    """USD per million tokens from the router's own model list (cheapest live provider)."""
    import httpx
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get('https://router.huggingface.co/v1/models', headers={'Authorization': f'Bearer {token}'})
    response.raise_for_status()
    found = {}
    for item in response.json().get('data', []):
        base = tervor_base.by_model(item.get('id'))
        for provider in item.get('providers', []) if base else []:
            pricing = provider.get('pricing') or {}
            if provider.get('status') == 'live' and {'input', 'output'} <= set(pricing):
                price = dict(input=float(pricing['input']), output=float(pricing['output']))
                if base.model not in found or sum(price.values()) < sum(found[base.model].values()):
                    found[base.model] = price
    return found


def cli(argv: list[str] | None = None) -> int:
    import asyncio
    parser = argparse.ArgumentParser(description=__doc__.split('\n', 1)[0])
    parser.add_argument('--run', action='store_true', help='Run both candidates through HF Inference Providers')
    args = parser.parse_args(argv)
    if not args.run:
        print(encoded(summary()))
        return 0
    token = os.environ.get('HF_TOKEN', '').strip()
    if not token:
        print(encoded({'status': 'not_configured', 'settings': ['HF_TOKEN']}))
        return 2
    limit = cap()
    async def go():
        prices = await router_prices(token)
        return await bakeoff(hf_router(token, prices=prices), limit=limit)
    report = asyncio.run(go())
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(json.dumps(report, sort_keys=True, indent=1) + '\n')
    print(encoded(summary(report)))
    return 0


if __name__ == '__main__':
    sys.exit(cli())
