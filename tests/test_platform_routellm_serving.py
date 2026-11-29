"""Offline conditional-serving gate, failure containment and exact router hooks."""
import ast
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import threading
from types import SimpleNamespace
import uuid

import pytest

import graduate
import routellm_shadow as routing

ROOT = Path(__file__).resolve().parents[1]
TENANT = uuid.UUID(int=1)


def policy():
    row = {'model': 'placeholder-strong', 'routellm_weak_model': 'placeholder-weak',
           'routellm_threshold': .5, 'rung': 1, 'max_tokens_out': 64, 'priority': 'standard'}
    row['candidate_model'] = routing.configuration(row).candidate
    return row


def promoted():
    move = graduate.promote_if_proven(policy(), graduate.Evidence(samples=200, agreement=1),
                                      datetime.now(timezone.utc), automatic=False)
    assert move.action == 'promote'
    return move.policy


def tank_stub():
    return SimpleNamespace(model_call_refusal=lambda *args, **kwargs: None, box_region=lambda: 'us-east')


@pytest.mark.parametrize('samples,agreement,automatic,action', [
    (199, 1, False, 'hold'), (200, .989, False, 'hold'),
    (200, .99, True, 'hold'), (200, .99, False, 'promote')])
def test_existing_proof_and_founder_gates(samples, agreement, automatic, action):
    row = policy()
    move = graduate.promote_if_proven(row, graduate.Evidence(samples=samples, agreement=agreement),
                                      datetime.now(timezone.utc), automatic=automatic)
    assert move.action == action
    assert graduate.router_cannot_serve(row['candidate_model'])  # Unchanged generic guard.
    if action == 'promote':
        assert move.policy['previous_model'] == row['model']
        assert move.policy['rung'] == 1 and not move.policy['semantic_cache']
    if automatic:
        assert move.reason == 'proven, waiting for a person'


@pytest.mark.parametrize('field,value', [('model', 'placeholder-other-strong'),
    ('routellm_weak_model', 'placeholder-other-weak'), ('routellm_threshold', .6)])
def test_changed_configuration_cannot_promote(field, value):
    row = policy()
    row[field] = value
    assert graduate.promote_if_proven(row, graduate.Evidence(samples=200, agreement=1),
                                     datetime.now(timezone.utc), automatic=False).action == 'hold'


@pytest.mark.asyncio
@pytest.mark.parametrize('score,expected', [(.2, 'placeholder-weak'), (.5, 'placeholder-strong'), (.8, 'placeholder-strong')])
async def test_serving_scores_last_user_prompt(monkeypatch, score, expected):
    seen = []
    monkeypatch.setattr(routing, 'score', lambda prompt: seen.append(prompt) or score)
    result = await routing.serve(tank_stub(), promoted(), [
        {'role': 'user', 'content': 'placeholder-first'}, {'role': 'assistant', 'content': 'placeholder-answer'},
        {'role': 'user', 'content': 'placeholder-last'}], tenant_id=TENANT)
    assert seen == ['placeholder-last']
    assert result['model'] == expected and result['score'] == score


@pytest.mark.asyncio
@pytest.mark.parametrize('reason', ['busy', 'urgent', 'fingerprint', 'not_promoted', 'refused'])
async def test_strong_fallback_without_scoring(monkeypatch, reason):
    row = promoted()
    tank = tank_stub()
    priority = 'standard'
    if reason == 'busy':
        monkeypatch.setattr(routing, '_pending', 4)
    elif reason == 'urgent':
        priority = 'urgent'
    elif reason == 'fingerprint':
        row['routellm_threshold'] = .6
    elif reason == 'not_promoted':
        row['promoted_at'] = None
    else:
        tank.model_call_refusal = lambda *args, **kwargs: 'placeholder-refused'
    def unexpected(_prompt):
        pytest.fail('scorer must not run for this fallback')
    monkeypatch.setattr(routing, 'score', unexpected)
    decision = await routing.serve(tank, row, [], tenant_id=TENANT, priority=priority)
    assert decision['model'] == 'placeholder-strong' and decision['score'] is None


@pytest.mark.asyncio
@pytest.mark.parametrize('invalid', [None, float('nan'), 2])
async def test_failed_or_invalid_scorer_uses_strong(monkeypatch, invalid):
    def score(_prompt):
        if invalid is None:
            raise RuntimeError('placeholder-score-error')
        return invalid
    monkeypatch.setattr(routing, 'score', score)
    result = await routing.serve(tank_stub(), promoted(), [], tenant_id=TENANT)
    assert result['model'] == 'placeholder-strong' and result['score'] is None


@pytest.mark.asyncio
async def test_timeout_retains_slot_until_thread_completes(monkeypatch):
    release = threading.Event()
    def score(_prompt):
        release.wait(timeout=5)
        return .2
    monkeypatch.setattr(routing, 'score', score)
    monkeypatch.setattr(routing, 'SERVE_TIMEOUT_SECONDS', .01)
    try:
        result = await routing.serve(tank_stub(), promoted(), [], tenant_id=TENANT)
        assert result['model'] == 'placeholder-strong'
        assert routing._pending == 1
    finally:
        release.set()
        async def drained():
            while routing._pending:
                await asyncio.sleep(0)
        await asyncio.wait_for(drained(), 2)


def test_deferred_policy_suppresses_both_shadow_paths_and_preserves_decision():
    row = promoted()
    row['candidate_model'] = 'placeholder-stale-candidate'
    decision = {'model': 'placeholder-weak', 'score': .2, 'threshold': .5,
                'weak_model': 'placeholder-weak', 'config': 'placeholder-config'}
    resolved = routing.serving_policy(row, decision)
    assert resolved['rung'] == 1 and resolved['model'] == decision['model']
    assert resolved['candidate_model'] is None and resolved['shadow_rate'] == 0
    assert routing.configuration(resolved) is None
    assert resolved['_routellm_served'] == decision


def test_rollback_restores_strong_model():
    result = graduate.rollback_if_dropped(promoted(), graduate.Evidence(rejected=1, judged=1),
                                          datetime.now(timezone.utc))
    assert result.action == 'rollback' and result.policy['model'] == 'placeholder-strong'
    assert result.policy['previous_model'] is None and result.policy['rung'] == 1


def test_run_route_keeps_reviewed_hooks_and_code_streaming_body():
    source = (ROOT / 'tank/main.py').read_text()
    node = next(n for n in ast.parse(source).body if isinstance(n, ast.AsyncFunctionDef) and n.name == '_run_route')
    function = ast.get_source_segment(source, node)
    old, skipping, hooks = [], False, 0
    for line in function.splitlines(keepends=True):
        if '# BEGIN ROUTELLM SERVING ' in line:
            assert not skipping
            skipping = True
            hooks += 1
        elif '# END ROUTELLM SERVING ' in line:
            assert skipping
            skipping = False
        elif not skipping:
            old.append(line)
    assert hooks == 2 and not skipping
    # Paid admission wraps the reviewed body; it must remain on the public path.
    functions = {n.name: n for n in ast.parse(source).body if isinstance(n, ast.AsyncFunctionDef)}
    for caller, callee in [('run_route', '_paid_route'), ('_paid_route', '_run_route')]:
        assert any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == callee
                   for n in ast.walk(functions[caller]))
    # Engine cache adds isolated C1 options, C5 prefix/usage and I8 automatic scheduling.
    # Engine adds deterministic local generation, coalesced memory/system
    # messages, free-model batch handling and scalar-only trace metadata. Paid admission and streaming
    # remain in this body; protect all bytes outside the two RouteLLM hooks.
    # Engine stage 3 (#826) merges the C5 all-provider request options, {} unless
    # ENGINE_C5_ALL_PROVIDERS_ENABLED=true, into the gateway body.
    # Calibrated reuse gates the normalized SQL path and attaches cutoff evidence to the local receipt.
    # Stage 2 validates the final coding payload before paid admission.
    assert hashlib.sha256(''.join(old).encode()).hexdigest() == '1ed2082e753d33946a03cd3e9d6b21011d8ace9e686600e999da45ca32a33614'


@pytest.mark.asyncio
@pytest.mark.parametrize('served', [True, False])
async def test_revalidation_resolves_target_and_records_concrete_model(monkeypatch, served):
    """Revalidation hands the exact candidate to Tank's normal route, which resolves a RouteLLM
    target and records the concrete model on its own ledger row (covered against the real route
    in test_platform_registry_integration.py). Revalidation itself only bills the platform,
    switches reuse and fallbacks off, and ties the route's ledger row to its job."""
    import skala_revalidation as revalidation
    from fastapi import HTTPException
    row = promoted()
    platform = uuid.UUID(int=1)
    statements, routed, lookups = [], [], []
    ledger = uuid.uuid4()
    class Connection:
        async def execute(self, sql, *args):
            statements.append((sql, args))
        async def fetchval(self, sql, *args):
            lookups.append((sql, args))
            return .001
    class Pool:
        @asynccontextmanager
        async def acquire(self):
            yield Connection()
    async def run_route(request, *, _paid_policy):
        routed.append((request, _paid_policy))
        if not served:
            raise HTTPException(502, {'ledger_id': str(ledger)})
        return SimpleNamespace(ledger_id=ledger, model_dump=lambda: {
            'content': 'placeholder-result', 'model': 'placeholder-weak', 'cost_usd': .001, 'ledger_id': ledger})
    tank = tank_stub()
    tank.pool = lambda: Pool()
    tank.run_route = run_route
    tank.RouteRequest = tank.Message = lambda **values: SimpleNamespace(**values)
    tank._llm = lambda *args, **kwargs: pytest.fail('revalidation must not call a provider outside the route')
    context = SimpleNamespace(calls=0, cost_usd=0, evaluation_case=3, receipts=[])
    owner = uuid.UUID(int=7)  # the tenant whose policy override is being revalidated
    job = {'id': uuid.uuid4(), 'policy': row, 'model': row['model'], 'task_type': 'placeholder.task', 'policy_tenant_id': owner}
    token = revalidation.ACTIVE.set(job)
    try:
        result = revalidation.eval_context(tank, SimpleNamespace(agent='placeholder', ref='placeholder.skill@1.0.0'), context)
        if served:
            output = await result._model(task_type='placeholder.task', messages=[{'role': 'user', 'content': 'placeholder'}])
            assert output['content'] == 'placeholder-result' and output['model'] == 'placeholder-weak'
        else:
            with pytest.raises(RuntimeError, match='Model revalidation call failed'):
                await result._model(task_type='placeholder.task', messages=[{'role': 'user', 'content': 'placeholder'}])
    finally:
        revalidation.ACTIVE.reset(token)
    (request, selected), = routed
    # Billed to the platform, never to the tenant whose policy is being checked.
    assert request.tenant_id == platform and owner != platform
    assert (request.agent, request.task_type, request.skill) == ('placeholder', 'placeholder.task', 'placeholder.skill@1.0.0#preview')
    assert request.case_ref == f"skala-revalidation:{job['id']}:3:1" and request.home_region == 'us-east'
    assert [(m.role, m.content) for m in request.messages] == [('user', 'placeholder')]
    # The exact candidate, with fresh evidence: no reuse, no shadow, no fallback to another model.
    assert selected['model'] == row['model'] and selected['model'].startswith('routellm:')
    assert (selected['cache_scope'], selected['semantic_cache'], selected['candidate_model'],
            selected['shadow_rate'], selected['fallbacks']) == ('none', False, None, 0, [])
    # The route's own ledger row is linked to the job; revalidation writes no row and no amounts itself.
    assert len(statements) == 2
    assert all('UPDATE tank.ledger' in statement and 'INSERT' not in statement for statement, _ in statements)
    assert all(values == (ledger, platform, job['id']) and 'SET revalidation_id' in statement
               and 'WHERE id=$1 AND tenant_id=$2' in statement for statement, values in statements)
    assert all(not any(field in statement for field in ('cost_usd', 'tokens_in', 'tokens_out')) for statement, _ in statements)
    if served:
        assert not lookups and context.calls == 0
    else:
        # A failed call still counts, and its recorded cost is read from the platform's ledger row.
        assert context.calls == 1 and context.cost_usd == .001 and context.receipts == [{'ledger_id': str(ledger)}]
        assert lookups[0][1] == (ledger, platform)


@pytest.mark.asyncio
@pytest.mark.parametrize('already_in_messages', [False, True])
async def test_weak_refusal_checks_policy_system_prompt(monkeypatch, already_in_messages):
    row = promoted()
    row['system_prompt'] = 'placeholder-system'
    seen = []
    tank = tank_stub()
    def refusal(text, model, **kwargs):
        seen.append((text, model))
        return 'placeholder-refused' if 'placeholder-system' in text else None
    tank.model_call_refusal = refusal
    def unexpected(_prompt):
        pytest.fail('the refused weak model must not be scored')
    monkeypatch.setattr(routing, 'score', unexpected)
    messages = [{'role': 'user', 'content': 'placeholder-user'}]
    if already_in_messages:
        messages.insert(0, {'role': 'system', 'content': row['system_prompt']})
    result = await routing.serve(tank, row, messages, tenant_id=TENANT)
    assert result['model'] == 'placeholder-strong'
    assert seen == [('placeholder-system\nplaceholder-user', 'placeholder-weak')]


@pytest.mark.parametrize('samples,agreement,expected', [(200, .98, 'hold'), (30, 1, 'hold'), (200, .99, 'promote')])
def test_routellm_cannot_lower_founder_bar(samples, agreement, expected):
    row = {**policy(), 'eval_threshold': .95, 'min_shadow_samples': 30}
    move = graduate.promote_if_proven(row, graduate.Evidence(samples=samples, agreement=agreement),
                                     datetime.now(timezone.utc), automatic=False)
    assert move.action == expected


@pytest.mark.asyncio
@pytest.mark.parametrize('source_ref', ['placeholder-invalid', '', None])
async def test_malformed_gold_ledger_reference_skips_lookup(monkeypatch, source_ref):
    import training
    captured = []
    class Connection:
        async def fetchval(self, *args):
            pytest.fail('invalid UUID must never reach the ledger query')
    async def save(*args, **kwargs):
        captured.append(kwargs)
    monkeypatch.setattr(training, 'save_pair', save)
    monkeypatch.setattr(training, 'admits_training', lambda row: True)
    monkeypatch.setattr(training, 'regional_labels', lambda row: (None, None))
    row = dict(holdout=False, source='ledger', source_ref=source_ref, tenant_id=TENANT,
               agent='placeholder', skill_id='placeholder.skill', input={}, expected={},
               checked_by='placeholder-founder', id=uuid.UUID(int=2))
    await training.pair_from_gold(Connection(), row)
    assert captured[0]['teacher_model'] is None


@pytest.mark.asyncio
async def test_unauthorized_teacher_syntax_is_refused(monkeypatch):
    import command
    from command_tools.skala import code_plan
    async def authorized(actor):
        return actor
    monkeypatch.setattr(command, 'authorized_actor', authorized)
    actor = command.Actor(TENANT, 'placeholder-member', False)
    # Explicit Skala tool syntax from someone who may not use the tool is refused outright; it is
    # no longer handed on to the planner. Ordinary wording still falls through.
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as refused:
        await code_plan(actor, [{'role': 'user', 'content': 'skala.teachers placeholder.skill'}], None)
    assert refused.value.status_code == 403
    assert await code_plan(actor, [{'role': 'user', 'content': 'who taught placeholder.skill?'}], None) is None


@pytest.mark.parametrize('agreement,threshold,conditional,expected', [
    (.98, .95, True, 'rollback'), (.99, .95, True, 'hold'),
    (.99, .995, True, 'rollback'), (.98, .95, False, 'hold')])
def test_routellm_rollback_keeps_founder_bar(agreement, threshold, conditional, expected):
    row = {**promoted(), 'eval_threshold': threshold}
    if not conditional:
        row['model'] = 'placeholder-concrete-model'
    move = graduate.rollback_if_dropped(row, graduate.Evidence(live_agreement=agreement),
                                         datetime.now(timezone.utc))
    assert move.action == expected
    if expected == 'rollback':
        assert move.policy['model'] == 'placeholder-strong'
