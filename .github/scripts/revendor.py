"""Plan a Tank snapshot from the product's manifest and run its own updater."""
import argparse
import ast
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile

VENDOR = Path("vendor/tervory-tank")
BRANCH = "automation/tank-revendor"
CHASSIS = "agents/_chassis/chassis"
IDENTITY_FILES = ("tank/request_identity.py", "tank/product_identity.py", "tank/tenant_db.py",
                  "tank/command_tools/__init__.py", "tank/command_tools/_user_assertion.py")
ZINZAN_MANIFEST = "scripts/vendor-paths.json"
TIGER_SOURCE_RECORDS = ("scripts/gitleaks-provenance.json", "scripts/inherited-outcome.json")

REFRESH_SCRIPTS = ("scripts/vendor.py", "scripts/verify_vendor.py", "scripts/check_vendor.py",
                   "scripts/check-vendor.py", "scripts/check.py")
TOOL_PATHS = (*REFRESH_SCRIPTS, "scripts/vendor_snapshot.py", "cli-source.json", "build/vendor-cli.mjs")
INVENTORY_QUERY = """query($endCursor: String) {
  organization(login: "Tervory-AI") {
    repositories(first: 100, after: $endCursor, isArchived: false, isFork: false) {
      nodes {
        nameWithOwner
        TOOL_FIELDS
        tank: object(expression: "HEAD:vendor/tervory-tank/SOURCE") { __typename }
        cli: object(expression: "HEAD:cli-source.json") { ... on Blob { text } }
      }
      pageInfo { hasNextPage endCursor }
    }
  }
}""".replace("TOOL_FIELDS", "\n".join(
    f'tool{i}: object(expression: "HEAD:{path}") {{ ... on Blob {{ {"text" if path in REFRESH_SCRIPTS else "__typename"} }} }}'
    for i, path in enumerate(TOOL_PATHS)
))


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args])


def runtime_files(tank, commit):
    chassis = git(tank, "ls-tree", "-r", "--name-only", commit, "--", CHASSIS).decode().splitlines()
    if f"{CHASSIS}/app.py" not in chassis:
        raise ValueError("Missing chassis in Tank source")
    return sorted([name for name in chassis if name.endswith(".py")] + list(IDENTITY_FILES))


def with_runtime_paths(manifest, required):
    current = manifest["tervory-tank"]
    return {**manifest, "tervory-tank": sorted(set(current).union(required))}


def products(tank):
    lock = json.loads((tank / "ops/servers/products-lock.json").read_text())
    repos = {item["repo"] for item in lock["products"].values()}
    # Split products can vendor Tank before their first server image exists.
    records = subprocess.check_output(["gh", "api", "graphql", "--paginate", "-f", "query=" + INVENTORY_QUERY,
                                       "--jq", ".data.organization.repositories.nodes[] | @json"], text=True)
    eligible = set()
    visible = set()
    for line in records.splitlines():
        node = json.loads(line)
        repo = node["nameWithOwner"]
        visible.add(repo)
        cli = json.loads((node["cli"] or {}).get("text") or "{}")
        if repo not in repos and not node["tank"] and cli.get("repository") != "https://github.com/Tervory-AI/tervory-tank.git":
            continue
        if not re.fullmatch(r"Tervory-AI/tervory-[a-z0-9-]+", repo):
            raise ValueError("Invalid product repository")
        scripts = {path: blob.get("text", "") for i, path in enumerate(TOOL_PATHS)
                   if (blob := node[f"tool{i}"]) is not None}
        if choose_tool(scripts):
            eligible.add(repo)
    if missing := repos - visible:
        print("Product inventory cannot read: " + ", ".join(sorted(missing)), file=sys.stderr)
        if not eligible:
            raise ValueError("No readable product with a supported refresh command")
    return sorted(eligible)


def paths(product):
    for name in ("scripts/vendor-paths.json", "VENDORED-PATHS.txt", "VENDOR-PATHS.txt",
                 VENDOR / "VENDORED-PATHS.txt", VENDOR / "PATHS.txt", "scripts/vendor-source.json"):
        path = product / name
        if path.exists():
            if path.suffix == ".json":
                data = json.loads(path.read_text())
                if isinstance(data, dict):
                    if name == "scripts/vendor-paths.json":
                        return data["tervory-tank"]
                    return data["files"]
                return data
            return path.read_text().splitlines()
    if (product / "cli-source.json").is_file() and (product / "build/vendor-cli.mjs").is_file():
        script = (product / "build/vendor-cli.mjs").read_text()
        archive = re.search(r"'archive',pin\.commit,([^\]]+)\]", script)
        if archive:
            return ast.literal_eval("[" + archive[1] + "]")
    verifier = product / "scripts/verify_vendor.py"
    if verifier.is_file():
        # Workspace keeps its shared directories and root-level copies in the verifier.
        groups = workspace_groups(product)
        if "shared" in groups:
            return groups["shared"] + groups.get("copies", [])
    raise ValueError(f"No supported product manifest in {product}")


def workspace_groups(product):
    verifier = product / "scripts/verify_vendor.py"
    return {node.targets[0].id: ast.literal_eval(node.value)
            for node in ast.parse(verifier.read_text()).body
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in {"shared", "copies"}}


def output_paths(product, repo):
    if repo == "tervory-window":
        return ["cli-source.json"]
    outputs = [str(VENDOR)]
    if repo == "tervory-base":
        outputs.append("scripts/vendor-source.json")
    if repo == "tervory-zinzan":
        outputs.append(ZINZAN_MANIFEST)
    if repo == "tervory-tiger":
        outputs.extend(TIGER_SOURCE_RECORDS)
    if repo == "tervory-workspace":
        for path in workspace_groups(product).get("copies", []):
            if not path.startswith("tests/") or ".." in PurePosixPath(path).parts:
                raise ValueError("Invalid Workspace copy destination")
            outputs.append(path)
    return outputs


def affected(product, changed):
    roots = paths(product)
    if product.name in {"tervory-base", "tervory-zinzan", "tervory-tiger"}:
        roots = [*roots, ".github/scripts/revendor.py"]
    if product.name in {"tervory-base", "tervory-zinzan"}:
        roots = [*roots, CHASSIS, *IDENTITY_FILES]
    if not isinstance(roots, list) or not roots:
        raise ValueError("Empty vendor manifest")
    for root in roots:
        if not isinstance(root, str) or not root or PurePosixPath(root).is_absolute() or ".." in PurePosixPath(root).parts:
            raise ValueError("Invalid manifest path")
    return any(path == root or path.startswith(root.rstrip("/") + "/") for path in changed for root in roots)


def choose_tool(scripts):
    if "scripts/vendor_snapshot.py" in scripts and "scripts/check_vendor.py" in scripts:
        return "scripts/vendor_snapshot.py"
    if "cli-source.json" in scripts and "build/vendor-cli.mjs" in scripts:
        return "build/vendor-cli.mjs"
    return next((name for name in REFRESH_SCRIPTS if "--refresh" in scripts.get(name, "")), None)


def snapshot_tool(product):
    return choose_tool({name: (product / name).read_text() if name in REFRESH_SCRIPTS else ""
                        for name in TOOL_PATHS if (product / name).is_file()})


def prepare(tank, product, commit, patch):
    env = dict(os.environ, TANK_SOURCE_DIR=str(tank), TANK_SOURCE_REPO=str(tank))
    vendor = product / VENDOR

    def run(*command):
        subprocess.run(command, cwd=product, env=env, check=True)

    tool = snapshot_tool(product)
    if tool == "scripts/vendor_snapshot.py":
        manifest = json.loads((product / "scripts/vendor-paths.json").read_text())
        if isinstance(manifest, dict):
            if product.name == "tervory-zinzan" and f"{CHASSIS}/app.py" in manifest["tervory-tank"]:
                updated = with_runtime_paths(manifest, runtime_files(tank, commit))
                if updated != manifest:
                    (product / ZINZAN_MANIFEST).write_text(json.dumps(updated, indent=2) + "\n")
            run(sys.executable, tool, "--refresh", "tervory-tank", tank, commit)
        else:
            # Rig requires an empty destination to construct a fresh object proof.
            with tempfile.TemporaryDirectory(dir=product.parent) as scratch:
                vendor.rename(Path(scratch) / "previous")
                run(sys.executable, tool, tank, commit)
        run(sys.executable, "scripts/check_vendor.py")
    elif tool == "build/vendor-cli.mjs":
        pin = product / "cli-source.json"
        original = pin.read_text()
        old = json.loads(original)["commit"]
        if not re.fullmatch("[0-9a-f]{40}", old) or original.count(old) != 1:
            raise ValueError("Invalid CLI source pin")
        pin.write_text(original.replace(old, commit))
        run("node", "build/vendor-cli.mjs", tank)
    elif tool:
        source_args = [tank] if product.name == "tervory-workspace" and tool == "scripts/verify_vendor.py" else []
        additions = []
        if product.name == "tervory-base":
            for name in sorted(set(runtime_files(tank, commit)) - set(paths(product))):
                additions.extend(["--include", name])
        run(sys.executable, tool, "--refresh", commit, *additions, *source_args)
        if additions:
            # Base verifies membership against the Git index as well as its tree proof.
            git(product, "add", "-A", "--", str(VENDOR))
        run(sys.executable, tool, *source_args)
    else:
        raise ValueError("Product needs its own snapshot command before its verified PR can be opened")
    if vendor.exists() and (vendor / "SOURCE").exists() and (vendor / "SOURCE").read_text().strip() != commit:
        raise ValueError("Snapshot tool did not advance SOURCE")
    if product.name == "tervory-tiger":
        for name in TIGER_SOURCE_RECORDS:
            path = product / name
            record = json.loads(path.read_text())
            path.write_text(json.dumps({**record, "source": commit}, indent=2) + "\n")
    git(product, "add", "-A", "--", *output_paths(product, product.name))
    patch.write_bytes(git(product, "diff", "--cached", "--binary", "--full-index", "--no-ext-diff"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["products", "plan", "prepare"])
    parser.add_argument("--tank", type=Path, default=Path.cwd())
    parser.add_argument("--product", type=Path)
    parser.add_argument("--before")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--changed", action="append")
    parser.add_argument("--patch", type=Path)
    args = parser.parse_args()
    tank = args.tank.resolve()
    if args.operation == "products":
        print(json.dumps(products(tank)))
        return
    product = args.product.resolve()
    if args.operation == "plan":
        changed = args.changed
        if changed is None:
            changed = git(tank, "diff", "--no-renames", "--name-only", "-z", args.before, args.head).decode().split("\0")
        plan = []
        if affected(product, changed):
            entry = {"repo": product.name, "branch": BRANCH}
            if snapshot_tool(product) is None:
                entry["blocked"] = "Missing product snapshot command"
            plan.append(entry)
        print(json.dumps(plan))
    else:
        commit = git(tank, "rev-parse", "--verify", f"{args.head}^{{commit}}").decode().strip()
        prepare(tank, product, commit, args.patch)


if __name__ == "__main__":
    main()
