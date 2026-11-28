"""Exercise the publisher's explicit-path interface, then import its staged snapshot."""
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/scripts"))
from revendor import VENDOR, git, prepare


def test_published_chassis_imports_from_clean_snapshot(tmp_path):
    product = tmp_path / "tervory-base"
    scripts = product / "scripts"
    scripts.mkdir(parents=True)
    # An older product lists the app but lacks the modules added in T4.
    (scripts / "vendor-source.json").write_text(json.dumps({"files": ["agents/_chassis/chassis/app.py"]}))
    (scripts / "check_vendor.py").write_text("""
import argparse, json, os, subprocess
from pathlib import Path
parser = argparse.ArgumentParser()
parser.add_argument('--refresh')
parser.add_argument('--include', action='append', default=[])
args = parser.parse_args()
manifest = Path('scripts/vendor-source.json')
paths = json.loads(manifest.read_text())['files']
root = Path('vendor/tervory-tank')
if args.refresh:
    paths = sorted(set(paths + args.include))
    for name in paths:
        dest = root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(subprocess.check_output(['git', '-C', os.environ['TANK_SOURCE_REPO'],
                                                  'show', args.refresh + ':' + name]))
    (root / 'SOURCE').write_text(args.refresh)
    manifest.write_text(json.dumps({'files': paths}))
else:
    tracked = subprocess.check_output(['git', 'ls-files', '--', str(root)], text=True).splitlines()
    assert set(tracked) == {str(root / name) for name in [*paths, 'SOURCE']}
""")
    git(product, "init", "-q")
    git(product, "add", "scripts")
    git(product, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.org", "commit", "-qm", "fixture")
    commit = git(ROOT, "rev-parse", "HEAD").decode().strip()
    prepare(ROOT, product, commit, tmp_path / "snapshot.patch")
    exported = tmp_path / "export"
    git(product, "checkout-index", "--all", "--prefix=" + str(exported) + os.sep)
    subprocess.run([sys.executable, "-I", "-c", """
from pathlib import Path
import importlib, pkgutil, sys
root = Path.cwd()
sys.path[:0] = [str(root / 'agents/_chassis'), str(root / 'tank')]
import chassis.app
import request_identity
assert Path(request_identity.__file__).is_relative_to(root)
for entry in pkgutil.iter_modules(chassis.__path__):
    mod = importlib.import_module('chassis.' + entry.name)
    assert Path(mod.__file__).is_relative_to(root)
"""], cwd=exported / VENDOR, check=True)
