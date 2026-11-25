"""Automatic gold: every case is proven by a source, a consensus or its tests."""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest

import tervor_autogold as autogold
import tervor_corpus
import tervor_gold
import tervor_dataset
from training_jobs import round_one
from test_train1 import database as _database

database = _database
ROOT = Path(__file__).resolve().parents[1]
FFL = ROOT / 'tests/fixtures/base-atf/0925-ffl-list-complete.txt.gz'
JUDGMENT = """FACTS
The placeholder supplier delivered machinery.
ISSUES
Whether the placeholder agreement was binding.
REASONING
The signed writing established agreement.
ORDER
The application is granted with costs.
"""
PASS = {'scores': dict.fromkeys(autogold.METRICS, 1.), 'judge': 'fixture-judge', 'revision': 'r1'}


def statute(**changes):
    return {'source_id': 'fixture-law', 'document_id': 'act-1', 'version_id': 'v1', 'kind': 'statute',
            'citation': 'Act 1 s 2', 'title': 'Placeholder Act', 'status': 'current', 'effective_to': None,
            'text': 'A seller must deliver goods of the agreed quality.', **changes}


def observation(**changes):
    return {'id': uuid4(), 'url': 'https://shop.example/item', 'ts': datetime(2026, 11, 20, tzinfo=timezone.utc),
            'price': '19.99', 'currency': 'USD', 'availability': 'in_stock', 'method': 'structured',
            'evidence': 'Widget now $19.99, in stock', **changes}


def test_base_gold_is_checked_against_the_atf_listing_itself():
    built = tervor_corpus.base_from_ffl(FFL, gold_limit=50, train_limit=100)
    assert built['source_records'] == 77611 and len(built['rows']) == 100 and len(built['gold']) == 50
    raw, records = tervor_corpus.read_ffl(FFL)
    licences = {r['licence_key']: r for r in records}
    for case in built['gold']:
        proof = case['verification']
        assert proof['method'] == 'source' and proof['evidence']['authority'] == 'ATF FFL listing'
        assert proof['evidence']['file_sha256'] == built['source_sha256']
        assert autogold.valid(proof)
    case = deepcopy(built['gold'][0])
    case['expected']['name'] = 'A DIFFERENT DEALER'
    assert autogold.check_base_ffl(case, licences, file_sha256=built['source_sha256']) is None
    assert autogold.check_base_ffl(built['gold'][0], licences, file_sha256='not-a-hash') is None
    held = {tervor_registry_digest(c['input']) for c in built['gold']}
    assert not held & {tervor_registry_digest(r['input']) for r in built['rows']}
    assert {r['provider'] for r in built['rows']} == {'tervory'}


def tervor_registry_digest(value):
    from tervor_registry import digest
    return digest(value)


def test_zenas_gold_is_checked_against_the_statute_or_judgment_text():
    cite = tervor_corpus.zenas_case(statute())
    assert autogold.check_zenas_text(cite, statute())['text_sha256']
    assert autogold.check_zenas_text(cite, statute(status='superseded')) is None
    assert autogold.check_zenas_text(cite, statute(citation='Act 9 s 9')) is None
    assert autogold.check_zenas_text(cite, statute(text='Something else entirely.')) is None
    judgment = statute(kind='case', title='Placeholder civil matter', text=JUDGMENT, version_id='j1')
    outcome = tervor_corpus.zenas_case(judgment)
    assert outcome['expected'] == {'order': 'The application is granted with costs.', 'outcome': 'granted'}
    assert autogold.check_zenas_text(outcome, judgment)['fields'] == ['order', 'outcome']
    wrong = deepcopy(outcome)
    wrong['expected']['outcome'] = 'dismissed'
    assert autogold.check_zenas_text(wrong, judgment) is None
    built = tervor_corpus.zenas_from_documents([statute(document_id=f'd{i}', version_id=f'v{i}',
        citation=f'Act {i} s 1', text=f'Provision {i} requires notice.') for i in range(60)])
    assert built['gold'] and all(c['verification']['method'] == 'source' for c in built['gold'])
    assert len(built['rows']) + len(built['gold']) == 60


def test_tiger_gold_is_checked_against_the_recorded_observation():
    seen = observation()
    case = tervor_corpus.tiger_case(seen)
    evidence = autogold.check_tiger_observation(case, seen)
    assert evidence['url'] == seen['url'] and evidence['observed_at'] == '2026-11-20T00:00:00+00:00'
    assert evidence['price'] == '19.99'
    assert autogold.check_tiger_observation(case, observation(id=seen['id'], price='21.00',
        evidence='Widget now $21.00, in stock')) is None
    assert autogold.check_tiger_observation(case, {**seen, 'url': 'https://other.example/item'}) is None
    hidden = observation(evidence='Widget in stock, call for price')
    assert autogold.check_tiger_observation(tervor_corpus.tiger_case(hidden), hidden) is None
    assert autogold.check_tiger_observation(case, {**seen, 'availability': 'sold_out'}) is None


@pytest.mark.asyncio
async def test_consensus_needs_two_independent_judges_checks_and_deepeval():
    case = dict(task_type='base.classify', input={'text': 'Two charges'}, expected='billing')
    async def scorer(case, answer):
        return PASS
    async def judges_from(*answers):
        async def ask(case):
            return [dict(model=m, answer=a) for m, a in answers]
        return ask
    proof, reason = await autogold.verify_case('base', case, judges=await judges_from(
        ('sonnet', 'billing'), ('deepseek-pro', ' Billing ')), scorer=scorer)
    assert proof['method'] == 'consensus' and reason == 'agreed'
    assert {j['provider'] for j in proof['evidence']['judges']} == {'anthropic', 'deepseek'}
    assert proof['deepeval']['scores'] == PASS['scores']
    for answers, why in ((((('sonnet', 'billing'), ('opus', 'billing'))), 'Fewer than two'),
                         ((('sonnet', 'billing'), ('deepseek-pro', 'technical')), 'disagreed'),
                         ((('sonnet', 'billing'), ('mystery-model', 'billing')), 'Fewer than two')):
        proof, reason = await autogold.verify_case('base', case, judges=await judges_from(*answers), scorer=scorer)
        assert proof is None and why in reason
    async def low(case, answer):
        return {'scores': {**PASS['scores'], 'faithfulness': .5}}
    proof, reason = await autogold.verify_case('base', case, judges=await judges_from(
        ('sonnet', 'billing'), ('deepseek-pro', 'billing')), scorer=low)
    assert proof is None and 'DeepEval' in reason
    bad = dict(task_type='base.extract', input={'text': 'x'}, expected={'state': 'Massachusetts'})
    proof, reason = await autogold.verify_case('base', bad, judges=await judges_from(
        ('sonnet', {'state': 'Massachusetts'}), ('deepseek-pro', {'state': 'Massachusetts'})), scorer=scorer)
    assert proof is None and 'deterministic' in reason
    proof, reason = await autogold.verify_case('tiger', case, judges=await judges_from(), scorer=scorer)
    assert proof is None and 'product' in reason


def test_round_one_refuses_unverified_gold():
    from test_tervor_round_one import fixture_bundle
    prepared = fixture_bundle('base')
    gold = deepcopy(prepared['gold'])
    for case in gold['cases']:
        case.pop('verification')
    from tervor_registry import digest
    gold['sha256'] = digest(gold['cases'])
    with pytest.raises(ValueError, match='verification'):
        round_one.bundle(round_one.PLATFORM, 'base', prepared['training']['rows'], gold)
    gold['cases'][0]['verification'] = {'method': 'consensus', 'evidence': {'judges': []}, 'deepeval': None}
    gold['sha256'] = digest(gold['cases'])
    with pytest.raises(ValueError, match='verification'):
        round_one.bundle(round_one.PLATFORM, 'base', prepared['training']['rows'], gold)


@pytest.mark.asyncio
async def test_stored_gold_keeps_its_proof_is_held_back_and_settles_candidates(database):
    import gold
    pool, rt = database
    tenant, other = uuid4(), uuid4()
    region = rt.box_region()
    built = tervor_corpus.base_from_ffl(FFL, tenant=tenant, gold_limit=200, train_limit=20)
    async with pool.acquire() as conn:
        assert await tervor_corpus.store_gold(conn, tenant, region, {**built, 'gold': built['gold']}) == 200
        snap = await tervor_gold.snapshot(conn, tenant, 'base', region)
        cases = tervor_gold.verified(snap, tenant, 'base')
        assert len(cases) == 200 and {c['verification']['method'] for c in cases} == {'source'}
        assert (await tervor_gold.snapshot(conn, other, 'base', region))['count'] == 0
        held = await tervor_gold.forbidden_inputs(conn, tenant, region)
        assert built['gold'][0]['input'] in held
        leak = tervor_dataset.row(tenant=tenant, product='base', kind='public', source='copy',
            provider='tervory', licence='public', source_ref='leak', task_type='base.ffl_extract',
            input=built['gold'][0]['input'], output=built['gold'][0]['expected'])
        with pytest.raises(ValueError, match='Gold input'):
            await tervor_dataset.collect(conn, tenant, 'base', region, public_rows=[leak])
        rows = await tervor_dataset.collect(conn, tenant, 'base', region, public_rows=built['rows'])
        prepared = round_one.bundle(tenant, 'base', rows['rows'], snap)
        assert prepared['training']['count'] == 20 and prepared['gold']['count'] == 200
        # Waiting held-out candidates settle without a human: proof or rejection.
        good = await gold.add_candidate(conn, tenant=tenant, skill='tiger.price_read', agent='tiger',
            value=tervor_corpus.tiger_case(observation())['input'], expected={'price': '19.99'},
            source='room', ref='a', holdout=True)
        bad = await gold.add_candidate(conn, tenant=tenant, skill='tiger.price_read', agent='tiger',
            value={'url': 'https://x.example', 'evidence': 'no price'}, expected={'price': '5.00'},
            source='room', ref='b', holdout=True)
        async def source(case):
            return {'authority': 'fixture'} if case['expected'] == {'price': '19.99'} else None
        counts = await autogold.settle(conn, tenant, region, 'tiger', source=source)
        assert counts == {'verified': 1, 'rejected': 1}
        states = {r['id']: (r['status'], r['checked_by']) for r in await conn.fetch(
            'SELECT id,status,checked_by FROM tank.gold_examples WHERE id=ANY($1::uuid[])', [good, bad])}
        assert states[good] == ('checked', 'auto:source') and states[bad][0] == 'rejected'
