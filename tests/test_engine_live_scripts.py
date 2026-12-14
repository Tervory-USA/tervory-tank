"""The live-proof client and the guided rollout, with fake Tank, servers, registry and GitHub."""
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

SHA = 'c' * 40
SECRET = 'do-not-print-me'


def test_rollout_order_is_the_engine_inventory_in_the_founder_order():
    sys.path.insert(0, str(ROOT / 'tests'))
    sys.path.insert(0, str(ROOT / 'tank'))
    import engine_all_on_world as rig
    import engine_admin
    assert rollout.ORDER == rig.ORDER and rollout.ONE == rig.ONE
    assert engine_admin.SWITCH_ORDER == rollout.ORDER and engine_admin.SWITCH_ONE == rollout.ONE
    assert rollout.ORDER[:2] == ('ENGINE_LEDGER_ENABLED', 'ENGINE_STATUS_NUMBERS_ENABLED')
    assert rollout.ORDER.index('ENGINE_ROUTER_LATENCY_ENABLED') + 1 == rollout.ORDER.index('ENGINE_ROUTER_ENABLED')
    assert rollout.ORDER[-1] == rollout.STRIPE
    workflow = (ROOT / '.github/workflows/engine-rollout.yml').read_text()
    choices = re.findall(r'^          - ([A-Z0-9_]+)$', workflow, re.M)
    assert choices == [rollout.short(name) for name in rollout.ORDER]


class Health:
    def __init__(self, ok, sha, release):
        self.ok, self.sha, self.release = ok, sha, release


class Servers:
    """Fake pair of servers: each runs one release (switches + id); promote and rollback move it.
    A release 'breaks' a server when it holds a switch listed in breaks_on (health never comes)."""

    def __init__(self, on=(), breaks_on=(), source='file', ids=None, b_on=None, unrecorded=False):
        switches = {n: n in on for n in rollout.ORDER}
        self.runs = {r: {'sha': SHA, 'release_id': '0' * 16, 'engine_switches': dict(switches),
                         'engine_switches_source': source} for r in rollout.ROLES}
        if b_on is not None:
            self.runs['b'] = {**self.runs['b'], 'engine_switches': {n: n in b_on for n in rollout.ORDER}}
        if unrecorded:
            for r in rollout.ROLES:
                self.runs[r].pop('engine_switches')
        self.previous = {r: None for r in rollout.ROLES}
        self.breaks_on, self.events, self.built = set(breaks_on), [], []
        self.ids = iter(ids or (f'{i:016x}' for i in range(1, 100)))

    def manifests(self):
        return {r: dict(m) if m else None for r, m in self.runs.items()}

    def health(self, role):
        m = self.runs[role]
        return Health(True, m['sha'], m['release_id'])

    def release(self, sha, switches, label):
        assert sha == SHA
        rel = rollout.Release('sha256:' + str(len(self.built)) * 64, next(self.ids))
        self.built.append((label, dict(switches), rel))
        return rel

    def promote(self, role, sha, rel):
        self.events.append(('promote', role, rel.release_id))
        switches = next(s for _, s, r in self.built if r == rel)
        if any(switches.get(n) for n in self.breaks_on):
            return False  # the server never reported the release; its tag went back
        self.previous[role] = self.runs[role]
        self.runs[role] = {'sha': sha, 'release_id': rel.release_id, 'engine_switches': switches,
                           'engine_switches_source': 'rollout'}
        return True

    def rollback(self, role):
        self.events.append(('rollback', role))
        self.runs[role], self.previous[role] = self.previous[role], self.runs[role]
        return True

    def settle(self, role, sha, release_id):
        self.events.append(('settle', role, release_id))
        return self.runs[role]['release_id'] == release_id

    def on(self, role):
        return [rollout.short(n) for n, v in self.runs[role]['engine_switches'].items() if v]


def passing(name, sha):
    return {'state': 'passed'}


def test_rollout_releases_each_missing_step_to_a_then_b_and_proves_each():
    servers = Servers(on=rollout.ORDER[:2])
    proved = []
    report, state = rollout.rollout(rollout.step_names('C5_ALL_PROVIDERS', False), servers,
                                    lambda name, sha: proved.append((name, sha)) or {'state': 'passed'})
    assert proved == [('ENGINE_C1_ENABLED', SHA), ('ENGINE_C4_ENABLED', SHA), ('ENGINE_C5_ALL_PROVIDERS_ENABLED', SHA)]
    # Each release holds exactly one more switch than the one before, in the agreed order.
    assert [(label, [rollout.short(n) for n, v in s.items() if v]) for label, s, _ in servers.built] == [
        ('C1', ['LEDGER', 'STATUS_NUMBERS', 'C1']),
        ('C4', ['LEDGER', 'STATUS_NUMBERS', 'C1', 'C4']),
        ('C5_ALL_PROVIDERS', ['LEDGER', 'STATUS_NUMBERS', 'C1', 'C4', 'C5_ALL_PROVIDERS'])]
    assert [e[:2] for e in servers.events] == [('promote', 'a'), ('promote', 'b')] * 3
    assert [r['step'] for r in report] == ['C1', 'C4', 'C5_ALL_PROVIDERS'] and all(r['kept'] for r in report)
    assert servers.on('a') == servers.on('b') == ['LEDGER', 'STATUS_NUMBERS', 'C1', 'C4', 'C5_ALL_PROVIDERS']
    assert rollout.release.reached(state) == 'C5_ALL_PROVIDERS'


def test_rollout_matches_the_agreed_order_end_to_end():
    servers = Servers()
    report, state = rollout.rollout(rollout.step_names('STRIPE_METERING', True), servers, passing)
    assert [label for label, _, _ in servers.built] == [rollout.short(n) for n in rollout.ORDER]
    assert all(state.values()) and len(report) == len(rollout.ORDER)


def test_a_failed_proof_rolls_both_servers_back_and_stops():
    servers = Servers(on=rollout.ORDER[:3])
    results = iter([{'state': 'passed'}, {'state': 'failed', 'detail': {'reason': 'graduation'}}])
    with pytest.raises(rollout.RolloutFailed) as stopped:
        rollout.rollout(rollout.step_names('IDEMPOTENCY', False), servers, lambda name, sha: next(results))
    report = stopped.value.report
    assert [(r['step'], r['kept']) for r in report] == [('C4', True), ('C5_ALL_PROVIDERS', False)]
    assert report[-1]['rolled_back'] == ['a', 'b'] and report[-1]['restored'] and report[-1]['reason'] == 'graduation'
    # Both servers are back on the C4 release (the release before the failed step).
    c4 = servers.built[0][2].release_id
    assert servers.runs['a']['release_id'] == servers.runs['b']['release_id'] == c4
    assert servers.on('a') == servers.on('b') == ['LEDGER', 'STATUS_NUMBERS', 'C1', 'C4']
    assert [label for label, _, _ in servers.built] == ['C4', 'C5_ALL_PROVIDERS'], 'nothing after the failed step'
    assert rollout.release.reached(stopped.value.state) == 'C4'


def test_a_failed_health_check_on_b_rolls_a_back_and_never_runs_the_proof():
    servers = Servers(on=())
    real_promote = servers.promote

    def promote(role, sha, rel):  # server b never reports the STATUS_NUMBERS release healthy
        if role == 'b' and servers.built[-1][0] == 'STATUS_NUMBERS':
            servers.events.append(('promote', role, rel.release_id))
            return False
        return real_promote(role, sha, rel)
    servers.promote = promote
    proved = []
    with pytest.raises(rollout.RolloutFailed) as stopped:
        rollout.rollout(rollout.step_names('C1', False), servers, lambda name, sha: proved.append(name) or {'state': 'passed'})
    assert proved == ['ENGINE_LEDGER_ENABLED'], 'no proof for a step that is not on both servers'
    row = stopped.value.report[-1]
    assert row['step'] == 'STATUS_NUMBERS' and row['promoted'] == ['a'] and row['proof'] == 'error'
    assert row['rolled_back'] == ['a', 'b'] and row['restored']
    ledger = servers.built[0][2].release_id
    assert servers.events[-2:] == [('rollback', 'a'), ('settle', 'b', ledger)]
    assert servers.runs['a']['release_id'] == servers.runs['b']['release_id'] == ledger
    assert servers.on('a') == servers.on('b') == ['LEDGER']


def test_a_failed_health_check_on_a_never_touches_b():
    servers = Servers(on=(), breaks_on={'ENGINE_LEDGER_ENABLED'})
    with pytest.raises(rollout.RolloutFailed) as stopped:
        rollout.rollout(rollout.step_names('LEDGER', False), servers, passing)
    assert servers.events == [('promote', 'a', servers.built[0][2].release_id), ('settle', 'a', '0' * 16)]
    assert stopped.value.report[0]['rolled_back'] == ['a'] and stopped.value.report[0]['promoted'] == []


def test_a_release_that_cannot_be_built_changes_nothing():
    servers = Servers()

    def broken(sha, switches, label):
        raise rollout.ReleaseFailed('the release bundle step failed')
    servers.release = broken
    with pytest.raises(rollout.RolloutFailed) as stopped:
        rollout.rollout(rollout.step_names('LEDGER', False), servers, passing)
    assert servers.events == [] and stopped.value.report[0]['proof'] == 'not run'


def test_rollout_refuses_out_of_order_state_before_changing_anything():
    servers = Servers(on=('ENGINE_LEDGER_ENABLED', 'ENGINE_C1_ENABLED'))
    with pytest.raises(rollout.Stop, match='STATUS_NUMBERS is off but later steps are on: C1'):
        rollout.rollout(rollout.step_names('C4', False), servers, passing)
    assert servers.built == [] and servers.events == []


@pytest.mark.parametrize('case, match', [
    ('split', 'different releases'), ('unrecorded', 'before engine switches were recorded'),
    ('stale-health', 'does not report its live release'), ('empty', 'no release yet')])
def test_rollout_refuses_servers_it_cannot_reason_about(case, match):
    servers = Servers(on=rollout.ORDER[:1], b_on=rollout.ORDER[:2] if case == 'split' else None,
                      unrecorded=case == 'unrecorded')
    if case == 'split':
        servers.runs['b']['release_id'] = '9' * 16
    if case == 'stale-health':
        servers.health = lambda role: Health(True, SHA, '')
    if case == 'empty':
        servers.runs['b'] = None
    with pytest.raises(rollout.Stop, match=match):
        rollout.starting_state(servers)
    assert servers.built == []


def test_stripe_metering_only_by_explicit_input():
    with pytest.raises(rollout.Stop, match='explicit'):
        rollout.step_names('STRIPE_METERING', False)
    with pytest.raises(rollout.Stop, match='only with through=STRIPE_METERING'):
        rollout.step_names('I8', True)
    assert rollout.step_names('I8', False)[-1] == 'ENGINE_I8_ENABLED'
    assert rollout.STRIPE not in rollout.step_names('I8', False)
    assert rollout.step_names('STRIPE_METERING', True) == list(rollout.ORDER)
    with pytest.raises(rollout.Stop, match='unknown step'):
        rollout.step_names('NOT_A_STEP', True)
    servers = Servers(on=rollout.ORDER[:-1])
    assert rollout.main(['check', '--through', 'STRIPE_METERING'], servers=servers) == 1
    assert rollout.main(['run', '--through', 'STRIPE_METERING', '--plan', 'p', '--root', '.'],
                        servers=servers, prove=passing) == 1
    assert servers.built == [] and servers.events == []


def test_rollout_already_on_does_nothing_and_never_prints_values(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(tmp_path / 'summary.md'))
    monkeypatch.setenv('GITHUB_OUTPUT', str(tmp_path / 'out'))
    monkeypatch.setenv('SERVER_SETTINGS', f'TANK_API_KEY={SECRET}\n')
    monkeypatch.setenv('TANK_API_KEY', SECRET)
    servers = Servers(on=rollout.ORDER[:5])
    args = ['run', '--through', 'C4', '--plan', 'p', '--root', '.']
    assert rollout.main(args, servers=servers, prove=passing) == 0
    assert servers.built == [] and servers.events == []
    assert 'every requested step was already on' in (tmp_path / 'summary.md').read_text()
    assert rollout.main(['check', '--through', 'SHARED_WORK'], servers=servers) == 0
    assert f'sha={SHA}' in (tmp_path / 'out').read_text()
    assert rollout.main(['run', '--through', 'SHARED_WORK', '--plan', 'p', '--root', '.'], servers=servers, prove=passing) == 0
    assert [label for label, _, _ in servers.built] == ['SHARED_WORK']
    assert 'reached=SHARED_WORK' in (tmp_path / 'out').read_text()
    printed = capsys.readouterr().out + (tmp_path / 'summary.md').read_text() + (tmp_path / 'out').read_text()
    assert SECRET not in printed


def test_rollout_failure_exits_non_zero_with_a_report(tmp_path, monkeypatch):
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(tmp_path / 'summary.md'))
    monkeypatch.setenv('GITHUB_OUTPUT', str(tmp_path / 'out'))
    servers = Servers()
    code = rollout.main(['run', '--through', 'LEDGER', '--plan', 'p', '--root', '.'], servers=servers,
                        prove=lambda name, sha: {'state': 'capped', 'detail': {'reason': 'cap'}})
    assert code == 1
    assert '| LEDGER | a b | capped | no | cap; rolled back: a and b |' in (tmp_path / 'summary.md').read_text()
    assert 'Step reached: none.' in (tmp_path / 'summary.md').read_text()
    assert 'reached=none' in (tmp_path / 'out').read_text()
    assert servers.runs['a']['release_id'] == servers.runs['b']['release_id'] == '0' * 16


class Run:
    """Records release.py subprocess calls; answers through GITHUB_OUTPUT like the real script."""

    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def __call__(self, argv, env):
        self.calls.append((argv, env))
        command = argv[2]
        with open(env['GITHUB_OUTPUT'], 'a') as out:
            if command == 'bundle':
                out.write('release_id=' + 'a' * 16 + '\n')
            if command == 'publish':
                out.write('digest=sha256:' + 'e' * 64 + '\n')
        return type('Done', (), {'returncode': 1 if command in self.fail else 0})()


def test_the_real_servers_call_release_py_with_names_only(tmp_path, monkeypatch):
    monkeypatch.setenv('SERVER_SETTINGS', f'TANK_API_KEY={SECRET}\n')
    run = Run()
    servers = rollout.ReleaseServers(root=tmp_path / 'live', plan=tmp_path / 'plan.json', work=tmp_path,
                                     run_id='77', run=run, registry=object(), probe=lambda role: None)
    switches = {n: n == 'ENGINE_LEDGER_ENABLED' for n in rollout.ORDER}
    rel = servers.release(SHA, switches, 'LEDGER')
    assert rel == rollout.Release('sha256:' + 'e' * 64, 'a' * 16)
    assert servers.promote('a', SHA, rel) and servers.rollback('b')
    commands = [argv[2:] for argv, _ in run.calls]
    switch_file = tmp_path / 'engine-switches-ledger.json'
    assert commands == [
        ['bundle', '--plan', str(tmp_path / 'plan.json'), '--out', str(tmp_path / 'bundle-ledger'),
         '--switches', str(switch_file), '--rollout', '--root', str(tmp_path / 'live')],
        ['publish', '--dir', str(tmp_path / 'bundle-ledger'), '--tag', f'{SHA}-e77-ledger'],
        ['promote', '--role', 'a', '--digest', rel.digest, '--sha', SHA, '--release-id', rel.release_id],
        ['rollback', '--role', 'b']]
    assert all(SECRET not in ' '.join(argv) for argv, _ in run.calls), 'secrets stay in the environment'
    assert rollout.release.load_switches(switch_file) == switches
    with pytest.raises(rollout.ReleaseFailed):
        rollout.ReleaseServers(root=tmp_path, plan=tmp_path, work=tmp_path, run_id='1', run=Run(fail={'publish'}),
                               registry=object(), probe=lambda role: None).release(SHA, switches, 'LEDGER')


class GitApi:
    def __init__(self, current):
        self.repo, self.current, self.calls = 'Tervory-AI/tervory-tank', current, []

    def request(self, method, path, body=None):
        import base64
        self.calls.append((method, path, body))
        if path.endswith('/git/ref/heads/main'):
            return 200, {'object': {'sha': 'f' * 40}}
        if '/contents/' in path:
            return 200, {'content': base64.b64encode(self.current.encode()).decode()}
        if path.endswith('/git/commits/' + 'f' * 40):
            return 200, {'tree': {'sha': 't' * 40}}
        if path.endswith('/git/trees'):
            return 201, {'sha': 'u' * 40}
        if path.endswith('/git/commits'):
            return 201, {'sha': '1234567890ab' + '0' * 28}
        if path.endswith('/git/refs'):
            return 201, {}
        if path.endswith('/pulls'):
            return 201, {'html_url': 'https://github.com/Tervory-AI/tervory-tank/pull/9'}
        return 404, None


def test_record_opens_one_pull_request_with_the_step_reached():
    api = GitApi((ROOT / 'ops/servers/engine-switches.json').read_text())
    assert rollout.record('C4', api, run_id='5') == 'https://github.com/Tervory-AI/tervory-tank/pull/9'
    tree = next(body for method, path, body in api.calls if path.endswith('/git/trees'))
    written = json.loads(tree['tree'][0]['content'])
    assert tree['tree'][0]['path'] == 'ops/servers/engine-switches.json'
    assert rollout.release.parse_switches(written) == rollout.state_through('C4')
    assert written['ENGINE_C1_ENABLED'] == '1' and written['ENGINE_LEDGER_ENABLED'] == 'true'
    ref = next(body for method, path, body in api.calls if path.endswith('/git/refs'))
    assert ref['ref'] == 'refs/heads/engine-rollout/1234567890ab'
    pull = next(body for method, path, body in api.calls if path.endswith('/pulls'))
    assert pull['base'] == 'main' and 'C4' in pull['title']
    same = GitApi(rollout.release.switch_file(rollout.state_through('C4')))
    assert rollout.record('C4', same) == '' and not any(m == 'POST' for m, _, _ in same.calls)


def test_workflows_run_the_proof_after_both_servers_nightly_and_behind_founder_approval():
    import yaml
    flows = {name: yaml.safe_load((ROOT / '.github/workflows' / f'{name}.yml').read_text())
             for name in ('engine-live-proof', 'engine-side-by-side', 'engine-rollout', 'server-engine-images', 'server-release')}
    after = flows['server-release']['jobs']['engine-live-proof']
    assert after['needs'] == 'release' and after['permissions'] == {'actions': 'write'}
    start = after['steps'][0]
    assert start['env']['SHA'] == '${{ needs.release.outputs.sha }}'
    assert 'actions/workflows/engine-live-proof.yml/dispatches' in start['run']
    assert "'inputs[trigger]=deploy'" in start['run'] and '"inputs[commit]=$SHA"' in start['run']
    dispatch = flows['engine-live-proof'][True]['workflow_dispatch']['inputs']
    assert 'deploy' in dispatch['trigger']['options'] and dispatch['commit']['type'] == 'string'
    assert after['if'] == "${{ needs.release.outputs.op == 'deploy' && needs.release.outputs.complete == 'true' }}"
    release_job = flows['server-release']['jobs']['release']
    promote = next(s for s in release_job['steps'] if s.get('id') == 'promote')
    # promoted is written only after the loop promoted every server without a failure.
    assert promote['run'].index('release.py promote') < promote['run'].index('promoted=$SERVERS')
    assert '--release-id "$RELEASE_ID"' in promote['run']
    assert 'engine-live-proof' not in flows['server-engine-images']['jobs'], 'not after a Coolify deploy any more'
    triggers = flows['engine-live-proof'][True]  # YAML reads the bare key "on" as True
    assert {'schedule', 'workflow_call', 'workflow_dispatch'} <= set(triggers)
    assert 'schedule' in flows['engine-side-by-side'][True]
    job = flows['engine-rollout']['jobs']['rollout']
    assert job['environment'] == 'production' and flows['engine-rollout']['concurrency']['group'] == 'server-release'
    assert set(flows['engine-rollout'][True]) == {'workflow_dispatch'}
    assert 'contents: write' not in yaml.safe_dump(job), 'only the record job may write'
    for name in ('engine-live-proof', 'engine-side-by-side', 'engine-rollout'):
        text = (ROOT / '.github/workflows' / f'{name}.yml').read_text()
        assert not re.search(r'COOLIFY_|coolify\.tervory|coolify-deploy|coolify-ops', text), f'{name} still uses Coolify'
        # Secrets only ever reach a step's environment, never a command line or a log line.
        assert not re.search(r'(echo|printf)[^\n]*\$\{\{\s*secrets\.', text)
        assert all('secrets.' not in line for line in text.splitlines() if line.strip().startswith(('run:', 'python3', 'set --')))
    assert not re.search(r'COOLIFY_|coolify\.tervory|/api/v1', (ROOT / '.github/scripts/engine_rollout.py').read_text())


def test_engine_status_reports_the_step_reached_from_tanks_own_settings(monkeypatch):
    sys.path.insert(0, str(ROOT / 'tank'))
    import engine_admin
    for name in rollout.ORDER:
        monkeypatch.delenv(name, raising=False)
    assert engine_admin.switches() == {'on': [], 'reached': None, 'in_order': True}
    for name, value in rollout.release.switch_settings(rollout.state_through('C4')).items():
        monkeypatch.setenv(name, value)
    assert engine_admin.switches() == {'on': ['LEDGER', 'STATUS_NUMBERS', 'C1', 'C4'], 'reached': 'C4', 'in_order': True}
    monkeypatch.setenv('ENGINE_C4_ENABLED', 'true')  # Tank reads C4 only as '1'
    monkeypatch.setenv('ENGINE_ROUTER_ENABLED', 'true')
    assert engine_admin.switches() == {'on': ['LEDGER', 'STATUS_NUMBERS', 'C1', 'ROUTER'], 'reached': 'ROUTER',
                                       'in_order': False}


def test_proof_fetch_sends_its_own_user_agent(monkeypatch):
    # Cloudflare refused urllib's default agent with HTTP 403 (server-release run 49174932691).
    seen = {}

    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self, limit): return b'{"ok": true}'

    class Opener:
        def open(self, request, timeout):
            seen.update(request.headers)
            return Response()

    monkeypatch.setattr(proof.urllib.request, 'build_opener', lambda handler: Opener())
    status, body = proof.fetch('k')('GET', '/health', None)
    assert (status, body) == (200, {'ok': True})
    assert seen['User-agent'].startswith('tervory-engine-live-proof/')


def test_proof_uses_the_key_the_servers_run_with(capsys):
    # Tank answers 404 to any key but its own (release proof run 49203842650): SERVER_SETTINGS wins.
    env = {'TANK_API_KEY': 'dummy-old', 'SERVER_SETTINGS': '# note\nPOSTGRES_PASSWORD=dummy\nTANK_API_KEY=dummy-server\n',
           'SERVER_SETTINGS_EXTRA': 'TANK_API_KEY=dummy-extra'}
    assert proof.service_key(env) == ('dummy-server', 'SERVER_SETTINGS')
    out = capsys.readouterr().out
    assert 'not the key in SERVER_SETTINGS' in out and 'dummy-server' not in out and 'dummy-old' not in out
    assert proof.service_key({'TANK_API_KEY': 'dummy-k', 'SERVER_SETTINGS_EXTRA': 'TANK_API_KEY=dummy-extra'}) == ('dummy-extra', 'SERVER_SETTINGS')
    assert proof.service_key({'TANK_API_KEY': 'dummy-k', 'SERVER_SETTINGS': 'TANK_API_KEY='}) == ('dummy-k', 'TANK_API_KEY secret')
    assert proof.service_key({}) == ('', 'TANK_API_KEY secret')
    import yaml
    job = yaml.safe_load((ROOT / '.github/workflows/engine-live-proof.yml').read_text())['jobs']['proof']
    assert job['environment'] == 'production'
    step = next(s for s in job['steps'] if s.get('name') == 'Run the live proof on the deployed engine')
    assert step['env']['SERVER_SETTINGS'] == '${{ secrets.SERVER_SETTINGS }}'


def test_proof_names_the_provider_keys_the_servers_get():
    env = {'SERVER_SETTINGS': 'OPENAI_API_KEY=\nANTHROPIC_API_KEY=dummy-a\n', 'SERVER_SETTINGS_EXTRA': 'XAI_API_KEY=dummy-x'}
    assert proof.provider_keys(env) == ['ANTHROPIC_API_KEY', 'XAI_API_KEY']
    assert proof.provider_keys({}) == []


def test_tank_receives_every_live_proof_setting():
    # Tank only sees what compose names (release 14 Dec: 503 "LIVE_PROOF_TENANT is not set").
    import yaml
    env = yaml.safe_load((ROOT / 'docker-compose.yml').read_text())['services']['tank']['environment']
    sys.path.insert(0, str(ROOT / 'tank'))
    import engine_live
    for name in (engine_live.PROOF_TENANT, engine_live.OTHER_TENANT, engine_live.PROOF_MODEL, engine_live.PROOF_CANDIDATE,
                 engine_live.PROOF_CAP, engine_live.FRONTIER_MODELS, engine_live.SIDE_CAP, engine_live.SIDE_CASES):
        assert env[name].startswith('${' + name + ':-'), name
    tenants = [env[n].split(':-')[1].rstrip('}') for n in (engine_live.PROOF_TENANT, engine_live.OTHER_TENANT)]
    assert len(set(tenants)) == 2 and all(re.fullmatch(r'[0-9a-f-]{36}', t) for t in tenants)
