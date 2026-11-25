"""Round-one data that does not wait for traffic: the public records products hold.

* Base: the ATF FFL listing (the file Base already imports).
* Zenas: statutes and court judgments in ``zenas_pool.documents``.
* Tiger: recorded price/stock observations (URL, time, page evidence).

Each source becomes training rows and held-out gold cases, split by a content
hash that never moves. Gold is verified against the same authoritative record
(tervor_autogold source route) and stored held out, so it can never train.
Outputs here are our own deterministic readings of public records (provider
``tervory``); no model authored them.
"""
from __future__ import annotations

import gzip
import hashlib
from pathlib import Path
from uuid import UUID

import tervor_autogold
import tervor_dataset
from tervor_registry import digest, encoded

PLATFORM = UUID('00000000-0000-0000-0000-000000000001')
GOLD_SHARE = 5          # one in five sources is held out, by content hash
MAX_GOLD = 1000
MAX_TRAIN = 20000
MAX_TEXT = 8000          # law texts longer than this are skipped, never truncated


def held(key: str) -> bool:
    return int(hashlib.sha256(key.encode()).hexdigest(), 16) % GOLD_SHARE == 0


def _rank(key: str) -> str:
    return hashlib.sha256(('rank:' + key).encode()).hexdigest()


def _split(items, *, train_limit, gold_limit):
    """Deterministic, bounded selection on both sides of a fixed split.

    The split key is the input itself, so one input can never sit on both
    sides; an input recorded with two different answers is dropped entirely.
    """
    answers, first = {}, {}
    for value in items:
        key = digest(value['input'])
        answers.setdefault(key, set()).add(digest(value['expected']))
        first.setdefault(key, value)
    train, gold = [], []
    for key in sorted((k for k, seen in answers.items() if len(seen) == 1), key=_rank):
        side = gold if held(key) else train
        if len(side) < (gold_limit if side is gold else train_limit):
            side.append(first[key])
    return train, gold


def corpus(tenant, product, train_cases, gold_cases, *, source, licence) -> dict:
    rows = [tervor_dataset.row(tenant=tenant, product=product, kind='public', source=source, provider='tervory',
                               licence=licence, source_ref=case['source_ref'], task_type=case['task_type'],
                               input=case['input'], output=case['expected']) for case in train_cases]
    return dict(product=product, rows=rows, gold=gold_cases)


# ---- Base: ATF FFL listing --------------------------------------------------

def read_ffl(path: Path) -> tuple[bytes, list[dict]]:
    from agents.base.engines.ffl.reference import MAX_BYTES, parse_file
    opener = gzip.open if Path(path).suffix == '.gz' else open
    with opener(path, 'rb') as stream:
        raw = stream.read(MAX_BYTES + 1)
    return raw, parse_file(raw)


def base_case(record: dict) -> dict:
    expected = {k: v for k, v in record.items() if k != 'raw'}
    return dict(task_type='base.ffl_extract', input={'record': record['raw']}, expected=expected,
                source_ref='atf:' + record['licence_key'], tolerance='exact')


def base_from_ffl(path: Path, *, tenant=PLATFORM, train_limit=MAX_TRAIN, gold_limit=MAX_GOLD) -> dict:
    raw, records = read_ffl(path)
    file_sha = hashlib.sha256(raw).hexdigest()
    licences = {record['licence_key']: record for record in records}
    train, gold = _split((base_case(r) for r in records),
                         train_limit=train_limit, gold_limit=gold_limit)
    verified = []
    for case in gold:
        evidence = tervor_autogold.check_base_ffl(case, licences, file_sha256=file_sha)
        if evidence:
            verified.append({**case, 'verification': tervor_autogold.record('source', evidence)})
    result = corpus(tenant, 'base', train, verified, source='ATF FFL listing ' + file_sha,
                    licence='US public record (ATF FFL listing)')
    result.update(source_sha256=file_sha, source_records=len(records))
    return result


# ---- Zenas: statutes and judgments in the law sources -------------------------

ZENAS_SQL = '''SELECT DISTINCT ON (document_id) source_id,document_id,version_id,kind,citation,title,
        text,status,effective_to FROM zenas_pool.documents
    WHERE jurisdiction=$1 AND kind IN ('statute','regulation','case') AND effective_to IS NULL
      AND status IS DISTINCT FROM 'superseded' AND length(text) BETWEEN 1 AND $2
    ORDER BY document_id,captured_at DESC LIMIT $3'''


def zenas_case(document: dict) -> dict | None:
    if document['kind'] == 'case':
        from agents.zenas.core.judgment_split import split_judgment
        split = split_judgment(str(document.get('title') or ''), str(document['text']))
        if split['status'] != 'split':
            return None
        output = split['output']
        return dict(task_type='zenas.court_outcome', input=split['input'],
                    expected={'order': output['order'], 'outcome': output['outcome']},
                    source_ref='law:' + document['version_id'], tolerance='exact')
    return dict(task_type='zenas.cite', input={'citation': document['citation'], 'request': 'Quote the provision.'},
                expected={'citation': document['citation'], 'title': document['title'], 'text': document['text']},
                source_ref='law:' + document['version_id'], tolerance='exact')


def zenas_from_documents(documents, *, tenant=PLATFORM, train_limit=MAX_TRAIN, gold_limit=MAX_GOLD) -> dict:
    by_version, items = {}, []
    for document in documents:
        document = dict(document)
        case = zenas_case(document)
        if case is not None:
            by_version[document['version_id']] = document
            items.append(case)
    train, gold = _split(items, train_limit=train_limit, gold_limit=gold_limit)
    verified = []
    for case in gold:
        evidence = tervor_autogold.check_zenas_text(case, by_version[case['source_ref'][4:]])
        if evidence:
            verified.append({**case, 'verification': tervor_autogold.record('source', evidence)})
    return corpus(tenant, 'zenas', train, verified, source='zenas_pool.documents',
                  licence='public law source; recorded per document')


async def zenas_documents(conn, region: str, *, limit=50000) -> list[dict]:
    jurisdiction = 'za' if region == 'za' else 'us'
    return [dict(row) for row in await conn.fetch(ZENAS_SQL, jurisdiction, MAX_TEXT, limit)]


# ---- Tiger: recorded observations ---------------------------------------------

TIGER_SQL = '''SELECT id,url,ts,price,currency,availability,method,evidence FROM agent_tiger.observations
    WHERE tenant_id=$1 AND price IS NOT NULL AND coalesce(evidence,'')<>'' ORDER BY ts DESC,id LIMIT $2'''


def tiger_case(observation: dict) -> dict | None:
    price = tervor_autogold.amount(observation.get('price'))
    if price is None:
        return None
    expected = {'price': price, 'currency': observation.get('currency') or None,
                'availability': observation.get('availability') or None}
    return dict(task_type='tiger.price_read', input={'url': observation['url'], 'evidence': observation['evidence']},
                expected=expected, source_ref='obs:' + str(observation['id']), tolerance='exact')


def tiger_from_observations(observations, *, tenant=PLATFORM, train_limit=MAX_TRAIN, gold_limit=MAX_GOLD) -> dict:
    by_id, items = {}, []
    for observation in observations:
        observation = dict(observation)
        case = tiger_case(observation)
        if case is not None:
            by_id[case['source_ref']] = observation
            items.append(case)
    train, gold = _split(items, train_limit=train_limit, gold_limit=gold_limit)
    verified = []
    for case in gold:
        evidence = tervor_autogold.check_tiger_observation(case, by_id[case['source_ref']])
        if evidence:
            verified.append({**case, 'verification': tervor_autogold.record('source', evidence)})
    return corpus(tenant, 'tiger', train, verified, source='tiger observations',
                  licence='recorded public page observation')


async def tiger_observations(conn, tenant=PLATFORM, *, limit=50000) -> list[dict]:
    return [dict(row) for row in await conn.fetch(TIGER_SQL, UUID(str(tenant)), limit)]


# ---- storage and round-one bundle ------------------------------------------------

async def store_gold(conn, tenant, region: str, built: dict) -> int:
    for case in built['gold']:
        await tervor_autogold.store(conn, tenant, region, built['product'], case, case['verification'],
                                    source='corpus:' + built['product'], source_ref=case['source_ref'])
    return len(built['gold'])


async def prepare(conn, product: str, region: str, *, ffl: Path | None = None, tenant=PLATFORM) -> dict:
    """Database restored -> one sealed round-one bundle for ``product``.

    Gold is stored first, so overlapping inputs are refused from training; the
    training set then joins corpus rows with every platform row rule 3 allows.
    """
    import tervor_gold
    from training_jobs.round_one import bundle
    if product == 'base':
        if ffl is None:
            raise ValueError('Base needs the ATF FFL listing file')
        built = base_from_ffl(ffl, tenant=tenant)
    elif product == 'zenas':
        built = zenas_from_documents(await zenas_documents(conn, region), tenant=tenant)
    elif product == 'tiger':
        built = tiger_from_observations(await tiger_observations(conn, tenant), tenant=tenant)
    else:
        raise ValueError('Round one covers Zenas, Base and Tiger')
    await store_gold(conn, tenant, region, built)
    data = await tervor_dataset.collect(conn, tenant, product, region, public_rows=built['rows'])
    gold = await tervor_gold.snapshot(conn, tenant, product, region)
    prepared = bundle(tenant, product, data['rows'], gold)
    prepared_rows = prepared['training']['count']
    return dict(bundle=prepared, report=dict(product=product, region=region, corpus_rows=len(built['rows']),
        training_rows=prepared_rows, gold_cases=gold['count'], excluded=data.get('excluded', {}),
        source_counts=data['source_counts'], bundle_sha256=prepared['sha256']))


def write(path: Path, prepared: dict) -> None:
    Path(path).write_text(encoded(prepared))
    Path(path).chmod(0o600)


async def main(products, region: str, out: Path, ffl: Path | None) -> dict:
    """Prepare sealed bundles from the restored database; never submits a job."""
    import os
    import asyncpg
    url = os.environ.get('DATABASE_URL', '')
    if not url:
        return {'status': 'not_configured', 'settings': ['DATABASE_URL']}
    out.mkdir(parents=True, exist_ok=True)
    conn = await asyncpg.connect(url)
    reports = {}
    try:
        for product in products:
            try:
                prepared = await prepare(conn, product, region, ffl=ffl)
            except ValueError as error:
                reports[product] = {'status': 'held', 'reason': str(error)}
                continue
            write(out / f'{product}.json', prepared['bundle'])
            reports[product] = {'status': 'prepared', **prepared['report']}
    finally:
        await conn.close()
    return {'status': 'done', 'region': region, 'paid_jobs': 0, 'products': reports}


def cli(argv=None):
    import argparse
    import asyncio
    import sys
    root = Path(__file__).resolve().parents[1]
    for path in (str(root), str(root / 'tank')):
        if path not in sys.path:
            sys.path.insert(0, path)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--product', action='append', choices=('zenas', 'base', 'tiger'), required=True)
    parser.add_argument('--region', choices=('us-east', 'za'), required=True)
    parser.add_argument('--ffl', type=Path, help='The ATF FFL listing file Base imports')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    result = asyncio.run(main(args.product, args.region, args.out, args.ffl))
    print(encoded(result))
    return result


if __name__ == '__main__':
    cli()
