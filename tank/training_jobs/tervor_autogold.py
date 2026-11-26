"""Automatic gold verification: no human review step, every case keeps its proof.

A gold case is accepted by one of three recorded routes:

* ``source``: the expected answer is checked against the authoritative record
  the product already reads (Base: the ATF FFL listing; Zenas: the statute or
  judgment text in the law sources; Tiger: the recorded price/stock
  observation with its URL and time);
* ``consensus``: at least two strong models from independent providers agree
  with the expected answer, the product's deterministic checks pass, and the
  DeepEval metrics clear ``GOLD_THRESHOLD``;
* ``tests``: a code case whose after-state passes its tests (tervor_code_own).

Judges may be barred training providers (engine rule 3): judging never creates
a training row. Every accepted case is stored held out (``holdout=true``), so
``tervor_gold.forbidden_inputs`` keeps it out of every training set.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
import re
from uuid import UUID

from training_jobs import tervor_providers
from tervor_registry import PRODUCT, digest, encoded

VERSION = 'tervor-autogold-1'
METHODS = frozenset({'source', 'consensus', 'tests', 'reviewed'})
AUTOMATIC = METHODS - {'reviewed'}
METRICS = ('correctness', 'faithfulness', 'task')
GOLD_THRESHOLD = .9
MIN_JUDGES = 2


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def squash(value) -> str:
    return ' '.join(str(value or '').split()).casefold()


def canonical(value):
    """Normalise an answer for agreement: JSON text is parsed, strings squashed."""
    if isinstance(value, str):
        text = value.strip()
        if text[:1] in '{[':
            try:
                return canonical(json.loads(text))
            except ValueError:
                pass
        return squash(text)
    if isinstance(value, dict):
        return {str(k): canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [canonical(v) for v in value]
    return value


def amount(value) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip().replace(',', '')
    if not re.fullmatch(r'\d{1,12}(?:\.\d{1,4})?', text):
        return None
    try:
        return format(Decimal(text).quantize(Decimal('.01')), 'f')
    except InvalidOperation:
        return None


def record(method: str, evidence: dict, *, deepeval=None) -> dict:
    if method not in AUTOMATIC or not isinstance(evidence, dict) or not evidence:
        raise ValueError('Automatic verification needs a method and its evidence')
    return json.loads(encoded(dict(method=method, version=VERSION, evidence=evidence,
                                   deepeval=deepeval, verified_at=now())))


def valid(verification) -> bool:
    if not isinstance(verification, dict) or verification.get('method') not in METHODS:
        return False
    if verification['method'] == 'reviewed':
        return bool(str(verification.get('checked_by') or '').strip())
    evidence = verification.get('evidence')
    if not isinstance(evidence, dict) or not evidence:
        return False
    if verification['method'] == 'consensus':
        return passes_deepeval(verification.get('deepeval'))
    return True


# ---- (a) authoritative source checks ---------------------------------------

def check_base_ffl(case: dict, licences: dict, *, file_sha256: str) -> dict | None:
    """The expected licence fields equal the ATF listing record for that licence."""
    from agents.base.engines.ffl.reference import project
    expected = case.get('expected')
    if not isinstance(expected, dict) or not re.fullmatch('[a-f0-9]{64}', file_sha256 or ''):
        return None
    found = licences.get(expected.get('licence_key'))
    if found is None:
        return None
    raw = case.get('input', {}).get('record') if isinstance(case.get('input'), dict) else None
    authority = {k: v for k, v in project(found['raw']).items() if k != 'raw'}
    if raw != found['raw'] or expected != authority:
        return None
    return dict(authority='ATF FFL listing', file_sha256=file_sha256, licence_key=authority['licence_key'],
                licence_number=authority['licence_number'], fields=sorted(authority))


def check_zenas_text(case: dict, document: dict) -> dict | None:
    """The cited text and citation match the current law-source document."""
    if (not isinstance(document, dict) or document.get('effective_to') is not None
            or document.get('status') == 'superseded' or not str(document.get('text') or '').strip()):
        return None
    expected, text = case.get('expected'), str(document['text'])
    if not isinstance(expected, dict):
        return None
    if case.get('task_type') == 'zenas.court_outcome':
        from agents.zenas.core.judgment_split import outcome_label
        order = str(expected.get('order') or '')
        label = outcome_label(order)
        if not order or squash(order) not in squash(text) or not label or label['outcome'] != expected.get('outcome'):
            return None
        checked = ['order', 'outcome']
    else:
        if (expected.get('citation') != document.get('citation')
                or not str(expected.get('text') or '').strip() or squash(expected['text']) not in squash(text)):
            return None
        checked = ['citation', 'text']
    return dict(authority='zenas_pool.documents', source_id=str(document.get('source_id') or ''),
                document_id=str(document.get('document_id') or ''), version_id=str(document.get('version_id') or ''),
                citation=str(document.get('citation') or ''), text_sha256=sha(text), fields=checked)


def check_tiger_observation(case: dict, observation: dict) -> dict | None:
    """The expected price and stock equal the recorded observation at its URL and time."""
    if not isinstance(observation, dict) or not observation.get('ts') or not observation.get('url'):
        return None
    value, expected = case.get('input'), case.get('expected')
    if not isinstance(value, dict) or not isinstance(expected, dict) or value.get('url') != observation['url']:
        return None
    price = amount(observation.get('price'))
    if price is None or expected.get('price') != price:
        return None
    for key in ('currency', 'availability'):
        if (expected.get(key) or None) != (observation.get(key) or None):
            return None
    evidence = str(observation.get('evidence') or '')
    if not evidence.strip() or value.get('evidence') != evidence:
        return None
    visible = {amount(m) for m in re.findall(r'\d[\d,]*(?:\.\d{1,4})?', evidence)}
    if price not in visible:
        return None
    ts = observation['ts']
    return dict(authority='tiger observation', observation_id=str(observation.get('id') or ''),
                url=observation['url'], observed_at=ts.isoformat() if hasattr(ts, 'isoformat') else str(ts),
                price=price, currency=observation.get('currency'), availability=observation.get('availability'),
                method=observation.get('method'), evidence_sha256=sha(evidence))


# ---- (b) model consensus with deterministic checks, (c) DeepEval ------------

def deterministic_checks(product: str, case: dict) -> list[tuple[str, bool]]:
    expected = case.get('expected')
    task = str(case.get('task_type') or '')
    checks = [('task_belongs_to_product', task.startswith(product + '.')),
              ('expected_present', expected not in (None, '', {}, [])),
              ('expected_is_json', _json(expected)),
              ('input_present', case.get('input') not in (None, '', {}, []))]
    if product == 'base' and isinstance(expected, dict):
        if 'state' in expected:
            checks.append(('state_code', bool(re.fullmatch('[A-Z]{2}', str(expected['state'])))))
        if 'licence_number' in expected:
            checks.append(('licence_number', bool(re.fullmatch(
                r'\d-\d{2}-\d{3}-\d{2}-[0-9A-Z]{2}-\d{5}', str(expected['licence_number'])))))
    if product == 'tiger' and isinstance(expected, dict) and 'price' in expected:
        checks.append(('price_amount', amount(expected['price']) == expected['price']))
    if product == 'zenas' and isinstance(expected, dict) and 'outcome' in expected:
        from training_jobs.evaluate import OUTCOMES
        checks.append(('court_outcome', expected['outcome'] in OUTCOMES))
    return checks


def _json(value) -> bool:
    try:
        encoded(value)
    except (TypeError, ValueError):
        return False
    return True


def passes_deepeval(scores) -> bool:
    values = scores.get('scores') if isinstance(scores, dict) else None
    return (isinstance(values, dict) and set(values) == set(METRICS)
            and all(type(values[k]) in (int, float) and math.isfinite(values[k])
                    and GOLD_THRESHOLD <= values[k] <= 1 for k in METRICS))


def consensus(product: str, case: dict, answers: list[dict], deepeval=None) -> tuple[dict | None, str]:
    """Two or more strong judges from independent providers agree; checks and DeepEval pass."""
    providers, agreeing = set(), []
    for item in answers:
        provider = tervor_providers.provider_of(item.get('model'))
        if not tervor_providers.may_judge(item.get('model')) or provider in providers:
            continue
        if canonical(item.get('answer')) != canonical(case.get('expected')):
            return None, 'A judge disagreed with the expected answer'
        providers.add(provider)
        agreeing.append(dict(model=str(item['model']), provider=provider, answer_sha256=digest(canonical(item['answer']))))
    if len(agreeing) < MIN_JUDGES:
        return None, 'Fewer than two independent judges agreed'
    checks = deterministic_checks(product, case)
    if not all(passed for _, passed in checks):
        return None, 'A deterministic product check failed'
    if not passes_deepeval(deepeval):
        return None, 'DeepEval metrics are below the gold threshold'
    evidence = dict(judges=agreeing, checks=[name for name, _ in checks], threshold=GOLD_THRESHOLD)
    return record('consensus', evidence, deepeval=json.loads(encoded(
        {'scores': deepeval['scores'], 'judge': deepeval.get('judge'), 'revision': deepeval.get('revision')}))), 'agreed'


async def verify_case(product: str, case: dict, *, source=None, judges=None, scorer=None) -> tuple[dict | None, str]:
    """Try the source route first, then consensus. Returns (verification, reason).

    ``source`` is an async callable returning evidence or None; ``judges`` returns
    [{'model','answer'}]; ``scorer`` returns DeepEval scores for the consensus.
    """
    if not PRODUCT.fullmatch(product) or not str(case.get('task_type') or '').startswith(product + '.'):
        return None, 'Case does not belong to this product'
    if source is not None:
        evidence = await source(case)
        if evidence:
            return record('source', evidence), 'source'
    if judges is None or scorer is None:
        return None, 'No authoritative source matched and no consensus judges are configured'
    answers = await judges(case)
    first = next((a for a in answers if canonical(a.get('answer')) == canonical(case.get('expected'))), None)
    scores = await scorer(case, first['answer']) if first else None
    return consensus(product, case, answers, scores)


# ---- storage ----------------------------------------------------------------

async def store(conn, tenant, region: str, product: str, case: dict, verification: dict, *,
                source: str, source_ref: str) -> UUID:
    """Persist one held-out, automatically verified gold case with its evidence."""
    import gold
    if region not in ('us-east', 'za') or not valid(verification) or verification['method'] == 'reviewed':
        raise ValueError('Only automatically verified gold can be stored here')
    if not str(case.get('task_type') or '').startswith(product + '.'):
        raise ValueError('Gold task does not match the product')
    return await conn.fetchval(
        """INSERT INTO tank.gold_examples
        (tenant_id,region,skill_id,agent,input,expected,source,source_ref,input_hash,holdout,tolerance,
         status,auto_label,auto_approved,checked_by,checked_at,label_source,verification)
        VALUES ($1,$2,$3,$4,$5::jsonb,$6::jsonb,$7,$8,$9,true,$10,'checked',true,true,$11,now(),$12,$13::jsonb)
        ON CONFLICT (tenant_id,region,skill_id,source,source_ref) DO UPDATE
        SET verification=EXCLUDED.verification,checked_by=EXCLUDED.checked_by,checked_at=now(),
            status='checked',auto_approved=true,holdout=true
        WHERE tank.gold_examples.status<>'rejected' AND tank.gold_examples.input=EXCLUDED.input
          AND tank.gold_examples.expected=EXCLUDED.expected
        RETURNING id""",
        UUID(str(tenant)), region, case['task_type'], product, encoded(case['input']), encoded(case['expected']),
        source, source_ref, gold.input_hash(case['input']), str(case.get('tolerance') or 'exact'),
        'auto:' + verification['method'], str(verification['evidence'].get('authority') or verification['method']),
        encoded(verification))


async def settle(conn, tenant, region: str, product: str, *, source=None, judges=None, scorer=None,
                 limit: int = 1000) -> dict:
    """Verify waiting held-out candidates automatically; failures are rejected with the reason."""
    rows = await conn.fetch('''SELECT id,skill_id,input,expected,tolerance,source,source_ref FROM tank.gold_examples
        WHERE tenant_id=$1 AND region=$2 AND agent=$3 AND holdout AND status='candidate'
        ORDER BY created_at,id LIMIT $4''', UUID(str(tenant)), region, product, limit)
    counts = {'verified': 0, 'rejected': 0}
    for row in rows:
        case = dict(id=str(row['id']), task_type=row['skill_id'], input=_obj(row['input']),
                    expected=_obj(row['expected']), tolerance=row['tolerance'], source=row['source'],
                    source_ref=row['source_ref'])
        verification, reason = await verify_case(product, case, source=source, judges=judges, scorer=scorer)
        if verification is None:
            await conn.execute('''UPDATE tank.gold_examples SET status='rejected',note=$3
                WHERE id=$1 AND tenant_id=$2 AND status='candidate' ''', row['id'], UUID(str(tenant)), 'auto: ' + reason)
            counts['rejected'] += 1
            continue
        await conn.execute('''UPDATE tank.gold_examples SET status='checked',auto_approved=true,
            checked_by=$3,checked_at=now(),verification=$4::jsonb WHERE id=$1 AND tenant_id=$2 AND status='candidate' ''',
            row['id'], UUID(str(tenant)), 'auto:' + verification['method'], encoded(verification))
        counts['verified'] += 1
    return counts


def _obj(value):
    return json.loads(value) if isinstance(value, str) else value


# ---- production judges and DeepEval through Tank -----------------------------

def judges_via_tank(rt, req, models, *, caller=None):
    """Ask each configured judge through Tank's ledgered route; answers only judge."""
    async def ask(case):
        answers = []
        for model in models:
            policy = await rt.load_policy(case['task_type'], req.tenant_id)
            selected = {**policy, 'model': model, 'candidate_model': None, 'shadow_rate': 0,
                        'cache_scope': 'none', 'semantic_cache': False, 'fallbacks': []}
            messages = [rt.Message(role='user', content=encoded(case['input']))]
            request = req.model_copy(update={'task_type': case['task_type'] + '#gold-judge',
                                            'priority': 'batch', 'messages': messages})
            answer = await rt._run_route(request, caller=caller, _paid_policy=selected)
            if answer.model == model:
                answers.append(dict(model=model, answer=answer.content))
        return answers
    return ask


def deepeval_via_tank(rt, req, *, caller=None):
    import engine_quality

    async def score(case, answer):
        policy = await rt.load_policy(case['task_type'], req.tenant_id)
        messages = [{'role': 'user', 'content': encoded(case['input'])}]
        request = req.model_copy(update={'task_type': case['task_type']})
        expected = case['expected'] if isinstance(case['expected'], str) else encoded(case['expected'])
        actual = answer if isinstance(answer, str) else encoded(answer)
        return await engine_quality.assess(rt, request, policy, 'gold-check', messages, expected, actual, caller)
    return score


def judge_models(value: str | None) -> list[str]:
    """TERVOR_GOLD_JUDGES: comma-separated roster aliases (a founder setting, names only)."""
    return [name.strip() for name in str(value or '').split(',') if name.strip()]
