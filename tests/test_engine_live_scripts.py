"""The live-proof client and the guided rollout, with fake Tank, Coolify and GitHub."""
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / '.github/scripts'


def load(name):
    sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


proof = load('engine_live_proof')
rollout = load('engine_rollout')
PASSED = {'id': 'r1', 'state': 'passed', 'detail': {
    'checks': [{'name': 'run 1 is paid', 'passed': True, 'detail': 'first answer paid with no memory'}],
    'runs': [{'run': 1, 'rung': 1, 'rung_name': 'frontier', 'cache_layer': None, 'model': 'luna', 'memory_hits': 0,
              'cost_usd': 0.000005, 'would_have_cost_usd': 0.000005},
             {'run': 3, 'rung': 4, 'rung_name': 'cache', 'cache_layer': 'C1', 'model': 'luna', 'memory_hits': 1,
              'cost_usd': 0.0, 'would_have_cost_usd': 0.000005}],
    'cost_usd': 0.000005, 'would_have_cost_usd': 0.00001, 'saved_usd': 0.000005, 'spent_today_usd': 0.001,
    'ledger': {'enabled': True, 'rows': 22, 'intact': True}}}
FAILED = {'id': 'r2', 'state': 'failed', 'detail': {
    'checks': [{'name': 'graduation', 'passed': False, 'detail': 'state candidate'}], 'runs': []}}


class Tank:
    """Fake Tank proof routes: answers 'running' a set number of times, then the result."""

    def __init__(self, result, polls=2, already=None):
        self.result, self.polls, self.already = result, polls, already
        self.calls = []

    def __call__(self, method, path, body):
        self.calls.append((method, path, body))
        if method == 'POST':
            if self.already:
                run, self.already = self.already, None
                return 200, {'id': run, 'state': 'running', 'already_running': True}
            return 200, {'id': self.result['id'], 'state': 'running', 'already_running': False}
        if self.polls:
            self.polls -= 1
            return 200, {'id': path.rsplit('/', 1)[1], 'state': 'running'}
        if path.endswith('/older'):
            return 200, {'id': 'older', 'state': 'passed', 'detail': {}}
        return 200, self.result


class GitHub:
    def __init__(self, opened=None):
        self.opened = opened or {}
        self.events = []

    def ensure_label(self):
        self.events.append('label')

    def open_incidents(self):
        return self.opened

    def open_issue(self, title, body):
        self.events.append(('open', title, body))
        return 7

    def set_body(self, number, body):
        self.events.append(('update', number, body))

    def comment(self, number, body):
        self.events.append(('comment', number))

    def close(self, number):
        self.events.append(('close', number))


def no_wait(_):
    return None


def test_proof_client_waits_for_the_result_and_sends_no_tenant():
    tank = Tank(PASSED)
    row = proof.run('proof', {'trigger': 'deploy', 'commit': 'a' * 40}, tank, sleep=no_wait)
    assert row['state'] == 'passed'
    posts = [c for c in tank.calls if c[0] == 'POST']
    assert posts == [('POST', '/v1/engine/live-proof/runs', {'trigger': 'deploy', 'commit': 'a' * 40})]
    assert all('tenant' not in json.dumps(body or {}) for _, _, body in tank.calls)
    assert [c[1] for c in tank.calls if c[0] == 'GET'] == ['/v1/engine/live-proof/runs/r1'] * 3


def test_proof_client_waits_out_a_running_proof_then_proves_the_new_deploy():
    tank = Tank(PASSED, polls=0, already='older')
    row = proof.run('proof', {'trigger': 'deploy'}, tank, sleep=no_wait)
    assert row['id'] == 'r1' and row['state'] == 'passed'
    assert [c[1] for c in tank.calls] == ['/v1/engine/live-proof/runs', '/v1/engine/live-proof/runs/older',
                                          '/v1/engine/live-proof/runs', '/v1/engine/live-proof/runs/r1']


def test_proof_client_gives_up_after_its_wait():
    tank = Tank(PASSED, polls=10**6)
    ticks = iter(range(0, 10**7, 600))
    row = proof.run('proof', {'trigger': 'nightly'}, tank, sleep=no_wait, clock=lambda: next(ticks), wait_s=2400)
    assert row['state'] == 'error' and 'no result after 40 minutes' in row['detail']['reason']


def test_proof_client_reports_tank_refusing_to_start():
    row = proof.run('proof', {'trigger': 'manual'}, lambda *a: (503, {'detail': 'LIVE_PROOF_TENANT is not set'}), sleep=no_wait)
    assert row['state'] == 'error' and 'LIVE_PROOF_TENANT is not set' in row['detail']['reason']


def test_pass_writes_the_summary_and_closes_the_incident(tmp_path, monkeypatch):
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(tmp_path / 'summary.md'))
    github = GitHub({proof.TITLES['proof']: {'number': 12}})
    out = tmp_path / 'result.json'
    code = proof.main(['proof', '--trigger', 'deploy', '--commit', 'b' * 40, '--output', str(out)],
                      call=Tank(PASSED, polls=0), github=github)
    assert code == 0
    text = (tmp_path / 'summary.md').read_text()
    assert 'Engine live proof: PASSED' in text and 'PASS run 1 is paid' in text
    assert '| 3 | cache | C1 | luna | 1 | $0.000000 | $0.000005 |' in text
    assert 'saved $0.000005' in text and 'chain intact' in text
    assert json.loads(out.read_text())['state'] == 'passed'
    assert github.events == ['label', ('comment', 12), ('close', 12)]


def test_failure_opens_one_incident_then_updates_it(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(tmp_path / 'summary.md'))
    github = GitHub()
    assert proof.main(['proof', '--trigger', 'nightly'], call=Tank(FAILED, polls=0), github=github) == 1
    assert github.events[1][0:2] == ('open', 'Engine live proof failed') and 'FAIL graduation' in github.events[1][2]
    assert '::error title=Engine live proof failed::failed' in capsys.readouterr().out
    again = GitHub({proof.TITLES['proof']: {'number': 7}})
    assert proof.main(['proof', '--trigger', 'nightly'], call=Tank(FAILED, polls=0), github=again) == 1
    assert again.events[1][0:2] == ('update', 7)


def test_capped_proof_fails_and_alerts():
    capped = {'id': 'r3', 'state': 'capped', 'detail': {'reason': 'daily cap', 'runs': [], 'cost_usd': 0}}
    github = GitHub()
    assert proof.main(['proof', '--trigger', 'nightly'], call=Tank(capped, polls=0), github=github) == 1
    assert github.events[1][0] == 'open'


def test_side_by_side_summary_lists_each_task_type_and_arm():
    row = {'id': 's1', 'state': 'passed', 'detail': {'by_task_type': {'engine.classify': {
        'engine': {'samples': 2, 'pass_rate': 1, 'correctness': 1, 'faithfulness': 1, 'task': 1, 'cost_usd': 0, 'latency_ms_p50': 9},
        'frontier:luna': {'samples': 2, 'pass_rate': 1, 'correctness': 1, 'faithfulness': .9, 'task': 1,
                          'cost_usd': 0.0001, 'latency_ms_p50': 40}}}, 'cost_usd': 0.0001, 'judge_cost_usd': 0, 'skipped': []}}
    text = proof.summary('side-by-side', row)
    assert '| engine.classify | engine | 2 | 1 | 1 | 1 | 1 | $0.000000 | 9 ms |' in text
    assert '| engine.classify | frontier:luna | 2 | 1 | 1 | 0.9 | 1 | $0.000100 | 40 ms |' in text
    tank = Tank({**row, 'id': 's1'}, polls=0)
    assert proof.main(['side-by-side', '--trigger', 'schedule', '--product', 'opli'], call=tank, github=GitHub()) == 0
    assert tank.calls[0] == ('POST', '/v1/engine/side-by-side/runs', {'trigger': 'schedule', 'product': 'opli'})


def test_proof_client_refuses_a_non_tervory_tank(monkeypatch):
    monkeypatch.setenv('TANK_URL', 'http://tank.example.com')
    with pytest.raises(SystemExit):
        proof.fetch('placeholder')


# ---------------------------------------------------------------- rollout


def test_rollout_order_is_the_engine_inventory_in_the_founder_order():
    sys.path.insert(0, str(ROOT / 'tests'))
    import engine_all_on_world as rig
    assert rollout.ORDER == rig.ORDER and rollout.ONE == rig.ONE
    assert rollout.ORDER[:2] == ('ENGINE_LEDGER_ENABLED', 'ENGINE_STATUS_NUMBERS_ENABLED')
    assert rollout.ORDER.index('ENGINE_ROUTER_LATENCY_ENABLED') + 1 == rollout.ORDER.index('ENGINE_ROUTER_ENABLED')
    assert rollout.ORDER[-1] == rollout.STRIPE
    workflow = (ROOT / '.github/workflows/engine-rollout.yml').read_text()
    choices = re.findall(r'^          - ([A-Z0-9_]+)$', workflow, re.M)
    assert choices == [rollout.short(name) for name in rollout.ORDER]


class Coolify:
    """Fake Coolify: env inventory, writes, deploys and health. Records every call."""

    def __init__(self, on=(), apps=('app1',), deploy_fails_for=(), secret='do-not-print-me'):
        self.env = {app: {name: rollout.on_value(name) for name in on} for app in apps}
        for app in apps:
            self.env[app]['SOME_SECRET'] = secret
        self.calls, self.deploy_fails_for, self.deploys = [], set(deploy_fails_for), 0
        self.last_deploy = {}

    def __call__(self, method, path, payload):
        self.calls.append((method, path, payload))
        app = path.split('/')[2] if path.startswith('/applications/') else None
        if method == 'GET' and path.endswith('/envs'):
            return 200, [{'key': k, 'value': v, 'is_preview': False} for k, v in self.env[app].items()]
        if method == 'PATCH':
            for item in payload['data']:
                self.env[app][item['key']] = item['value']
            return 201, None
        if method == 'POST' and path.startswith('/deploy'):
            self.deploys += 1
            target = path.split('uuid=')[1].split('&')[0]
            self.last_deploy[target] = dict(self.env[target])
            return 200, {'deployments': [{'deployment_uuid': f'd{self.deploys}'}]}
        if path.startswith('/deployments/'):
            return 200, {'status': 'finished'}
        if method == 'GET' and app:
            on = [n for n in self.deploy_fails_for if self.last_deploy.get(app, {}).get(n) in {'true', '1'}]
            return 200, {'status': 'exited:unhealthy' if on else 'running:healthy'}
        return 404, None


def waits():
    clock = iter(range(0, 10**7, 60))
    return {'sleep': no_wait, 'clock': lambda: next(clock)}


def writes(coolify):
    return [(path.split('/')[2], item['key'], item['value']) for method, path, payload in coolify.calls
            if method == 'PATCH' for item in payload['data']]


def test_rollout_switches_each_missing_step_in_order_and_proves_each():
    coolify = Coolify(on=rollout.ORDER[:2])
    proved = []
    report = rollout.rollout(rollout.step_names('C5_ALL_PROVIDERS', False), ['app1'], coolify,
                             lambda name: proved.append(name) or {'state': 'passed'}, **waits())
    assert proved == ['ENGINE_C1_ENABLED', 'ENGINE_C4_ENABLED', 'ENGINE_C5_ALL_PROVIDERS_ENABLED']
    assert writes(coolify) == [('app1', 'ENGINE_C1_ENABLED', '1'), ('app1', 'ENGINE_C4_ENABLED', '1'),
                               ('app1', 'ENGINE_C5_ALL_PROVIDERS_ENABLED', 'true')]
    assert [r['step'] for r in report] == ['C1', 'C4', 'C5_ALL_PROVIDERS'] and all(r['kept'] for r in report)
    assert coolify.deploys == 3


def test_rollout_switches_a_failed_proof_step_back_and_stops():
    coolify = Coolify(on=rollout.ORDER[:3])
    results = iter([{'state': 'passed'}, {'state': 'failed', 'detail': {'reason': 'graduation'}}])
    with pytest.raises(rollout.RolloutFailed) as stopped:
        rollout.rollout(rollout.step_names('IDEMPOTENCY', False), ['app1'], coolify, lambda name: next(results), **waits())
    report = stopped.value.report
    assert [(r['step'], r['kept']) for r in report] == [('C4', True), ('C5_ALL_PROVIDERS', False)]
    assert report[-1]['switched_back'] and report[-1]['redeployed'] and report[-1]['reason'] == 'graduation'
    assert coolify.env['app1']['ENGINE_C5_ALL_PROVIDERS_ENABLED'] == 'false'
    assert 'ENGINE_SHARED_WORK_ENABLED' not in coolify.env['app1']  # nothing after the failed step was touched
    assert writes(coolify)[-1] == ('app1', 'ENGINE_C5_ALL_PROVIDERS_ENABLED', 'false')


def test_rollout_switches_back_when_the_deploy_is_unhealthy():
    coolify = Coolify(on=(), deploy_fails_for={'ENGINE_LEDGER_ENABLED'})
    proved = []
    with pytest.raises(rollout.RolloutFailed) as stopped:
        rollout.rollout(rollout.step_names('STATUS_NUMBERS', False), ['app1'], coolify,
                        lambda name: proved.append(name) or {'state': 'passed'}, **waits())
    assert proved == [] and stopped.value.report[0]['deployed'] is False
    assert coolify.env['app1']['ENGINE_LEDGER_ENABLED'] == 'false'
    assert 'ENGINE_STATUS_NUMBERS_ENABLED' not in coolify.env['app1']


def test_rollout_refuses_out_of_order_state_before_changing_anything():
    coolify = Coolify(on=('ENGINE_LEDGER_ENABLED', 'ENGINE_C1_ENABLED'))
    with pytest.raises(rollout.Stop, match='STATUS_NUMBERS is off but later steps are on: C1'):
        rollout.rollout(rollout.step_names('C4', False), ['app1'], coolify, lambda name: {'state': 'passed'}, **waits())
    assert writes(coolify) == [] and coolify.deploys == 0


def test_stripe_metering_only_by_explicit_input():
    with pytest.raises(rollout.Stop, match='explicit'):
        rollout.step_names('STRIPE_METERING', False)
    assert rollout.step_names('I8', False)[-1] == 'ENGINE_I8_ENABLED'
    assert rollout.STRIPE not in rollout.step_names('I8', True)
    assert rollout.step_names('STRIPE_METERING', True) == list(rollout.ORDER)
    with pytest.raises(rollout.Stop, match='unknown step'):
        rollout.step_names('NOT_A_STEP', True)


def test_rollout_already_on_does_nothing_and_never_prints_values(tmp_path, monkeypatch, capsys):
    secret = 'do-not-print-me'
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(tmp_path / 'summary.md'))
    monkeypatch.setenv('ENGINE_ROLLOUT_APPS', 'app1,app2')
    coolify = Coolify(on=rollout.ORDER[:5], apps=('app1', 'app2'), secret=secret)
    assert rollout.main(['--through', 'C4'], api=coolify, prove=lambda name: {'state': 'passed'}) == 0
    assert writes(coolify) == [] and coolify.deploys == 0
    assert 'every requested step was already on' in (tmp_path / 'summary.md').read_text()
    coolify.env['app2'].pop('ENGINE_C5_ALL_PROVIDERS_ENABLED')
    assert rollout.main(['--through', 'C5_ALL_PROVIDERS'], api=coolify, prove=lambda name: {'state': 'passed'}) == 0
    assert writes(coolify) == [('app1', 'ENGINE_C5_ALL_PROVIDERS_ENABLED', 'true'), ('app2', 'ENGINE_C5_ALL_PROVIDERS_ENABLED', 'true')]
    printed = capsys.readouterr().out + (tmp_path / 'summary.md').read_text()
    assert secret not in printed and 'SOME_SECRET' not in printed


def test_rollout_writes_only_engine_switches():
    for name, value in (('SOME_SECRET', 'true'), ('ENGINE_LEDGER_ENABLED', 'anything')):
        with pytest.raises(rollout.Stop):
            rollout.write(Coolify(), 'app1', name, value)


def test_rollout_failure_exits_non_zero_with_a_report(tmp_path, monkeypatch):
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(tmp_path / 'summary.md'))
    monkeypatch.setenv('ENGINE_ROLLOUT_APPS', 'app1')
    monkeypatch.setattr(rollout, 'deploy', lambda api, app, **kw: True)
    coolify = Coolify()
    assert rollout.main(['--through', 'LEDGER'], api=coolify, prove=lambda name: {'state': 'capped', 'detail': {'reason': 'cap'}}) == 1
    assert '| LEDGER | yes | capped | no | cap |' in (tmp_path / 'summary.md').read_text()
    assert coolify.env['app1']['ENGINE_LEDGER_ENABLED'] == 'false'


def test_workflows_run_the_proof_after_deploy_nightly_and_behind_founder_approval():
    import yaml
    flows = {name: yaml.safe_load((ROOT / '.github/workflows' / f'{name}.yml').read_text())
             for name in ('engine-live-proof', 'engine-side-by-side', 'engine-rollout', 'deploy-on-merge')}
    after = flows['deploy-on-merge']['jobs']['engine-live-proof']
    assert after['needs'] == 'deploy' and after['uses'] == './.github/workflows/engine-live-proof.yml'
    assert after['with'] == {'trigger': 'deploy', 'commit': '${{ github.sha }}'}
    triggers = flows['engine-live-proof'][True]  # YAML reads the bare key "on" as True
    assert {'schedule', 'workflow_call', 'workflow_dispatch'} <= set(triggers)
    assert 'schedule' in flows['engine-side-by-side'][True]
    job = flows['engine-rollout']['jobs']['rollout']
    assert job['environment'] == 'production' and flows['engine-rollout']['concurrency']['group'] == 'coolify-deploy'
    assert set(flows['engine-rollout'][True]) == {'workflow_dispatch'}
    for name in ('engine-live-proof', 'engine-side-by-side', 'engine-rollout'):
        text = (ROOT / '.github/workflows' / f'{name}.yml').read_text()
        # Secrets only ever reach a step's environment, never a command line or a log line.
        assert not re.search(r'(echo|printf)[^\n]*\$\{\{\s*secrets\.', text)
        assert all('secrets.' not in line for line in text.splitlines() if line.strip().startswith(('run:', 'python3', 'set --')))
