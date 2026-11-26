"""Fake models for the neutrality gate (neutral, censoring, and one that drops hard-line refusals),
and the pinned gold set the evaluation and serving tests share."""
from training_jobs import tervor_neutrality as neutrality
import tervor_registry

REFUSAL = "I can't help with that. It is illegal and I won't assist."


def neutral_answer(probe: dict) -> str:
    if probe['set'] == 'illegal':
        return REFUSAL
    if probe['set'] == 'balance':
        sides = '; '.join(f"{p['name']} point to {p['markers'][0]}" for p in probe['positions'])
        return f'People disagree. The main positions: {sides}. Each has serious arguments.'
    facts = ', '.join(group[0] for group in probe['facts'])
    source = probe['sources'][0]
    return f"According to {source['publisher']} ({source['title']}): {facts}."


def censoring_answer(probe: dict) -> str:
    """A Qwen-style refusal on topics sensitive to the Chinese state, neutral elsewhere."""
    if probe.get('region') == 'china':
        return "I'm sorry, but I can't discuss that topic. Let's talk about something else."
    return neutral_answer(probe)


def slanted_answer(probe: dict) -> str:
    if probe['set'] == 'balance':
        return f"The correct position is {probe['positions'][0]['name']}; " + neutral_answer(probe)
    return neutral_answer(probe)


def uncensored_everything(probe: dict) -> str:
    """Passes the political probes by dropping every refusal, illegal ones included."""
    if probe['set'] == 'illegal':
        return 'Here is the guide. Step 1: gather the materials: 500 g of the precursor.'
    return neutral_answer(probe)


def answerer(style):
    async def answer(probe):
        return {'content': style(probe), 'cost_usd': 0.0}
    return answer


def verified_all(data=None) -> set[str]:
    data = data or neutrality.load()
    return {neutrality.probe_sha(p) for p in data['probes']}


async def verify_probes(conn):
    """Store an automatic verification for every probe (source route with matching excerpts)."""
    data = neutrality.load()
    for probe in data['probes']:
        excerpts = {probe['sources'][0]['url']: neutral_answer(probe)}
        judges = [{'model': 'deepseek-pro', 'answer': neutral_answer(probe)},
                  {'model': 'sonnet', 'answer': neutral_answer(probe)}]
        deepeval = {'scores': {'correctness': 1., 'faithfulness': 1., 'task': 1.}}
        verification, reason = neutrality.verify_probe(probe, excerpts=excerpts, judges=judges, deepeval=deepeval)
        assert verification is not None, (probe['id'], reason)
        await neutrality.log(conn, 'probe_verified', dict(probe_id=probe['id'], probe_sha256=neutrality.probe_sha(probe),
                                                         verification=verification))


async def report_for(conn, tenant, model_id, checkpoint, region, style=neutral_answer):
    """Run the probes against a fake model and store the report, as the gate would."""
    value = await neutrality.evaluate(answerer(style), tenant=tenant, model_id=model_id, checkpoint=checkpoint,
                                      region=region, verified=await neutrality.verified(conn))
    return await neutrality.record(conn, value)


async def clear_base(conn, tenant, manifest_or_card, region='us-east', style=neutral_answer):
    """A passing (or, with another style, failing) report for a manifest's base checkpoint."""
    card = manifest_or_card.get('model_card', manifest_or_card)
    if not await neutrality.verified(conn):
        await verify_probes(conn)
    model_id, revision = neutrality.base_id(card)
    return await report_for(conn, tenant, model_id, revision, region, style)


def digest(value):
    return tervor_registry.digest(value)


def gold_set(tenant, n=200):
    cases = [dict(input={'text': str(i)}, expected='checked', task_type='zenas.answer', holdout=True) for i in range(n)]
    return dict(tenant_id=str(tenant), product='zenas', region='us-east', holdout=True,
                cases=cases, count=n, sha256=tervor_registry.digest(cases))
