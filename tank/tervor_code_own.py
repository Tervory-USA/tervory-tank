"""Tervor Code set for Opli from Tervory's own repositories (our own data).

Each accepted diff is a merge on a repository's first-parent main line (the
build threads' merged pull requests). Its tests are the automatic check: the
after-state must pass the diff's own test files; when the before-state fails
the same tests the case is a bug fix, otherwise a multi-file patch. Diffs
without tests, or whose after-state fails, are dropped and counted. One in five
inputs is held out as gold (verification ``tests``), never trained on.

Rows are kind ``own``, provider ``tervory``. Nothing here submits a job.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile

TANK = Path(__file__).resolve().parent
if str(TANK) not in sys.path:
    sys.path.insert(0, str(TANK))
import tervor_autogold
import tervor_dataset
from tervor_registry import digest, encoded

PLATFORM = '00000000-0000-0000-0000-000000000001'
LICENCE = 'Tervory-owned source'
MAX_FILE = 48 * 1024
MAX_FILES = 12
TEST_COMMAND = ['python', '-m', 'pytest', '-q', '-p', 'no:cacheprovider']


def git(repo: Path, *args: str) -> str:
    return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, text=True,
                          timeout=120).stdout


def accepted(repo: Path, ref: str = 'HEAD', limit: int = 200) -> list[tuple[str, str, str]]:
    """(parent, merge, subject) for merges on the first-parent main line."""
    out = git(repo, 'log', '--first-parent', '--merges', f'-{limit}', '--format=%H %P%x09%s', ref)
    result = []
    for line in out.splitlines():
        head, _, subject = line.partition('\t')
        merge, *parents = head.split()
        if parents:
            result.append((parents[0], merge, subject.strip()))
    return result


def changed(repo: Path, parent: str, merge: str) -> list[str]:
    return [p for p in git(repo, 'diff', '--name-only', '--no-renames', parent, merge).splitlines() if p.endswith('.py')]


def is_test(path: str) -> bool:
    return PurePosixPath(path).name.startswith('test_') and 'tests' in PurePosixPath(path).parts


def read(repo: Path, rev: str, path: str) -> str | None:
    try:
        text = git(repo, 'show', f'{rev}:{path}')
    except subprocess.CalledProcessError:
        return None
    return text if len(text.encode()) <= MAX_FILE else None


def unpack(repo: Path, rev: str, directory: Path) -> None:
    """Check one revision out into ``directory`` through git itself (no archive extraction)."""
    index = Path(tempfile.mkdtemp(prefix='tervor-code-index-')) / 'index'
    env = {**os.environ, 'GIT_INDEX_FILE': str(index)}
    try:
        for args in (('read-tree', rev), ('checkout-index', '--all', '--force')):
            subprocess.run(['git', '-C', str(repo), f'--work-tree={directory}', *args], check=True,
                           capture_output=True, timeout=300, env=env)
    finally:
        index.unlink(missing_ok=True)
        index.parent.rmdir()


def run_tests(repo: Path, rev: str, tests: list[str], *, overlay: dict | None = None) -> dict:
    """Run the diff's tests on one tree. No credentials or provider keys reach it."""
    with tempfile.TemporaryDirectory(prefix='tervor-code-own-') as directory:
        root = Path(directory)
        unpack(repo, rev, root)
        for path, text in (overlay or {}).items():
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': directory,
               'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONPATH': directory}
        try:
            result = subprocess.run([sys.executable, *TEST_COMMAND[1:], *tests], cwd=root, env=env,
                                    capture_output=True, text=True, timeout=600)
            code, output = result.returncode, result.stdout[-4000:]
        except subprocess.TimeoutExpired:
            code, output = -1, 'timeout'
    return dict(returncode=code, output_sha256=hashlib.sha256(output.encode()).hexdigest())


def diff_case(repo: Path, name: str, parent: str, merge: str, subject: str, *, runner=run_tests) -> tuple[dict | None, str]:
    paths = changed(repo, parent, merge)
    tests = [p for p in paths if is_test(p)]
    code = [p for p in paths if not is_test(p)]
    if not tests:
        return None, 'no_tests'
    if not code or len(code) > MAX_FILES:
        return None, 'no_bounded_code_change'
    before = {p: read(repo, parent, p) for p in code}
    after = {p: read(repo, merge, p) for p in code}
    if any(text is None for text in after.values()) or any(len((text or '').encode()) > MAX_FILE for text in before.values()):
        return None, 'oversized_or_deleted'
    before = {p: text for p, text in before.items() if text is not None}
    passed = runner(repo, merge, tests)
    if passed['returncode'] != 0:
        return None, 'after_state_fails'
    # The diff's own tests against the before-state code.
    test_files = {p: read(repo, merge, p) or '' for p in tests}
    failed = runner(repo, parent, tests, overlay=test_files)
    task = 'opli.bug_fix' if failed['returncode'] != 0 else 'opli.multi_file_patch'
    case = dict(task_type=task, source_ref=merge,
                input={'instruction': subject or 'Apply the accepted change.', 'files': before, 'tests': test_files},
                expected={'files': after, 'commands': [TEST_COMMAND[:4] + tests]})
    evidence = dict(authority='own tests', repository=name, parent=parent, commit=merge, tests=tests,
                    after_returncode=passed['returncode'], after_output_sha256=passed['output_sha256'],
                    before_returncode=failed['returncode'], before_output_sha256=failed['output_sha256'])
    return {**case, 'evidence': evidence}, 'verified'


def build(repos: dict[str, Path], *, limit: int = 200, runner=run_tests) -> dict:
    """Sealed training snapshot plus held-out, test-verified gold for Opli."""
    rows, cases, skipped = [], [], {}
    for name, repo in sorted(repos.items()):
        for parent, merge, subject in accepted(repo, limit=limit):
            case, reason = diff_case(repo, name, parent, merge, subject, runner=runner)
            if case is None:
                skipped[reason] = skipped.get(reason, 0) + 1
                continue
            reference = f'https://github.com/Tervory-AI/{name}'
            if int(digest(case['input']), 16) % 5 == 0:
                cases.append(dict(input=case['input'], expected=case['expected'], task_type=case['task_type'],
                                  tolerance='tests', source=reference, source_ref=merge, provider='tervory',
                                  licence=LICENCE, holdout=True,
                                  verification=tervor_autogold.record('tests', case['evidence'])))
            else:
                rows.append(tervor_dataset.row(tenant=PLATFORM, product='opli', kind='own', source=reference,
                    provider='tervory', licence=LICENCE, source_ref=merge, task_type=case['task_type'],
                    input=case['input'], output=case['expected']))
    cases.sort(key=lambda case: digest(case['input']))
    gold = dict(tenant_id=PLATFORM, product='opli', region='us-east', holdout=True,
                cases=cases, count=len(cases), sha256=digest(cases))
    training = tervor_dataset.build(PLATFORM, 'opli', rows, gold_inputs=[c['input'] for c in cases])
    return dict(training=training, gold=gold, skipped=dict(sorted(skipped.items())),
                sha256=digest([training, gold]))


def cli(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('repos', nargs='+', type=Path, help='Local clones of Tervory repositories')
    parser.add_argument('--limit', type=int, default=200)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    result = build({path.resolve().name: path for path in args.repos}, limit=args.limit)
    args.out.write_text(encoded(result))
    args.out.chmod(0o600)
    print(encoded(dict(training_rows=result['training']['count'], gold_cases=result['gold']['count'],
                       skipped=result['skipped'], sha256=result['sha256'])))
    return result


if __name__ == '__main__':
    cli()
