import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github/scripts"))
import revendor
import publish_revendor


class RevendorTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def manifest(self, repo, path, value):
        product = self.root / repo
        target = product / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(value)
        return product

    def test_sample_dry_run_lists_only_affected_product_prs(self):
        selected = []
        for repo, manifest, value in (
            ("room-a", "scripts/vendor-paths.json", '["agents/_chassis/chassis/app.py"]'),
            ("room-b", "VENDORED-PATHS.txt", "agents/_chassis\n"),
            ("room-c", "vendor/tervory-tank/PATHS.txt", "agents/_brain\n"),
        ):
            product = self.manifest(repo, manifest, value)
            self.manifest(repo, "scripts/vendor.py", 'OPTION = "--refresh"')
            output = io.StringIO()
            with patch.object(sys, "argv", ["revendor", "plan", "--product", str(product),
                                            "--changed", "agents/_chassis/chassis/app.py"]):
                with contextlib.redirect_stdout(output):
                    revendor.main()
            selected.extend(json.loads(output.getvalue()))
        self.assertEqual(selected, [{"repo": repo, "branch": revendor.BRANCH} for repo in ("room-a", "room-b")])
        print("Dry-run PRs for agents/_chassis/chassis/app.py:", json.dumps(selected))

    def test_discovers_product_outside_server_lock_and_uses_its_tank_paths(self):
        server_lock = {"products": {"rig": {"repo": "Tervory-AI/tervory-rig"}}}
        tank = self.manifest("tank", "ops/servers/products-lock.json", json.dumps(server_lock))
        def inventory_node(name, files):
            node = {"nameWithOwner": "Tervory-AI/tervory-" + name, "tank": {"__typename": "Blob"}, "cli": None}
            for i, path in enumerate(revendor.TOOL_PATHS):
                node[f"tool{i}"] = {"text": files[path]} if path in files else None
            return json.dumps(node)

        tools = {"scripts/vendor_snapshot.py": "", "scripts/check_vendor.py": ""}
        discovered = "\n".join([inventory_node("zinzan", tools), inventory_node("rig", tools),
                                inventory_node("tisan", {"scripts/vendor.py": "verify_only()"}),
                                inventory_node("radix", {"scripts/verify_vendor.py": "verify_only()"})])
        with patch.object(subprocess, "check_output", return_value=discovered):
            self.assertEqual(revendor.products(tank), ["Tervory-AI/tervory-rig", "Tervory-AI/tervory-zinzan"])
        manifest = {"tervory-rig": ["agents/rig/app.py"], "tervory-tank": ["agents/_chassis/chassis/app.py"]}
        product = self.manifest("tervory-zinzan", "scripts/vendor-paths.json", json.dumps(manifest))
        self.assertTrue(revendor.affected(product, ["agents/_chassis/chassis/app.py"]))
        self.assertFalse(revendor.affected(product, ["agents/rig/app.py"]))

    def test_multisource_refresh_updates_only_tank(self):
        name = "tervory-zinzan"
        product = self.manifest(name, "scripts/vendor-paths.json", '{"tervory-tank": ["shared.py"]}')
        self.manifest(name, "vendor/tervory-tank/SOURCE", "0" * 40)
        self.manifest(name, "vendor/tervory-rig/SOURCE", "1" * 40)
        self.manifest(name, "scripts/vendor_snapshot.py", """
import sys
from pathlib import Path
flag, source, upstream, commit = sys.argv[1:]
assert flag == '--refresh' and source == 'tervory-tank' and Path(upstream).exists()
(Path('vendor') / source / 'SOURCE').write_text(commit)
""")
        self.manifest(name, "scripts/check_vendor.py", """
from pathlib import Path
assert Path('vendor/tervory-rig/SOURCE').read_text() == '1' * 40
assert Path('vendor/tervory-tank/SOURCE').read_text() == 'a' * 40
""")
        revendor.git(product, "init", "-b", "main")
        revendor.git(product, "add", ".")
        revendor.git(product, "-c", "user.name=Fixture", "-c", "user.email=test@example.org", "commit", "-qm", "fixture")
        revendor.prepare(self.root, product, "a" * 40, self.root / "snapshot.patch")
        self.assertEqual(revendor.git(product, "diff", "--cached", "--name-only").splitlines(),
                         [b"vendor/tervory-tank/SOURCE"])

    def test_missing_product_snapshot_tool_stops_before_publication(self):
        product = self.manifest("verify-only", "scripts/vendor.py", "print('verified')")
        with self.assertRaisesRegex(ValueError, "own snapshot"):
            revendor.prepare(self.root, product, "f" * 40, self.root / "proposed.patch")
        self.assertFalse((self.root / "proposed.patch").exists())

    def test_workspace_directory_and_copies(self):
        product = self.manifest("workspace", "scripts/verify_vendor.py",
                                'shared = ["agents/_brain"]\ncopies = ["test.js"]\n')
        self.assertTrue(revendor.affected(product, ["agents/_brain/new.py"]))
        self.assertTrue(revendor.affected(product, ["test.js"]))
        self.assertFalse(revendor.affected(product, ["agents/_brain_backup/new.py"]))

    def test_product_refresh_and_verified_patch(self):
        product = self.manifest("example", "scripts/vendor.py", """
import sys
from pathlib import Path
source = Path('vendor/tervory-tank/SOURCE')
if sys.argv[1:2] == ['--refresh']:
    source.write_text(sys.argv[2] + '\\n')
else:
    assert len(source.read_text().strip()) == 40
""")
        vendor = product / revendor.VENDOR
        vendor.mkdir(parents=True)
        (vendor / "SOURCE").write_text("0" * 40 + "\n")
        revendor.git(product, "init", "-b", "main")
        revendor.git(product, "add", ".")
        revendor.git(product, "-c", "user.name=Fixture", "-c", "user.email=test@example.org", "commit", "-qm", "fixture")
        commit = revendor.git(ROOT, "rev-parse", "HEAD").decode().strip()
        output = self.root / "snapshot.patch"
        revendor.prepare(self.root, product, commit, output)
        self.assertIn(commit, output.read_text())
        base = revendor.git(product, "rev-parse", "HEAD").decode().strip()
        revendor.git(product, "reset", "--hard", "HEAD")
        remote = self.root / "origin.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(product), str(remote)], check=True)
        revendor.git(product, "remote", "add", "origin", str(remote))
        revendor.git(product, "fetch", "origin")
        revendor.git(product, "remote", "set-head", "origin", "main")
        original = subprocess.check_output

        def capture(command, *args, **kwargs):
            if command[:2] == ["gh", "api"]:
                self.assertIn("head=Tervory-AI:" + revendor.BRANCH, command)
                return b"[1]"
            return original(command, *args, **kwargs)

        with patch.object(subprocess, "check_output", side_effect=capture):
            publish_revendor.publish(product, "Tervory-AI/tervory-test", base, commit, output)
            first = revendor.git(remote, "rev-parse", revendor.BRANCH)
            revendor.git(product, "reset", "--hard", base)
            publish_revendor.publish(product, "Tervory-AI/tervory-test", base, commit, output)
            self.assertEqual(revendor.git(remote, "rev-parse", revendor.BRANCH), first)
        self.assertEqual(revendor.git(remote, "rev-parse", "main").decode().strip(), base)
        self.assertEqual(revendor.git(remote, "show", revendor.BRANCH + ":vendor/tervory-tank/SOURCE").decode().strip(), commit)
