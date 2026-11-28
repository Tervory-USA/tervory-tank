"""Publish the verified patch from a clean runner with no product code execution."""
import json
from pathlib import Path
import re
import subprocess
import sys

from revendor import BRANCH, TIGER_SOURCE_RECORDS, VENDOR, ZINZAN_MANIFEST, git, output_paths, runtime_files, with_runtime_paths


def publish(product, repo, base, commit, patch):
    if not re.fullmatch(r"Tervory-AI/tervory-[a-z0-9-]+", repo):
        raise ValueError("Invalid product repository")
    if not all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (base, commit)):
        raise ValueError("Invalid revision")
    default = git(product, "symbolic-ref", "--short", "refs/remotes/origin/HEAD").decode().strip().removeprefix("origin/")
    if default == BRANCH or git(product, "rev-parse", "HEAD").decode().strip() != base:
        raise ValueError("Product default branch moved or conflicts with automation branch")
    allowed = output_paths(product, repo.split("/")[1])
    git(product, "apply", "--cached", "--binary", str(patch))
    files = git(product, "diff", "--cached", "--name-only", "-z", "--no-renames").decode().split("\0")
    if any(p and p not in allowed and not (str(VENDOR) in allowed and p.startswith(str(VENDOR) + "/")) for p in files):
        raise ValueError("Unexpected path in product snapshot")
    if repo.endswith("/tervory-zinzan"):
        previous = json.loads(git(product, "show", f"{base}:{ZINZAN_MANIFEST}"))
        expected = with_runtime_paths(previous, runtime_files(Path(__file__).resolve().parents[2], commit))
        if json.loads(git(product, "show", ":" + ZINZAN_MANIFEST)) != expected:
            raise ValueError("Unexpected change to product vendor manifest")
    if repo.endswith("/tervory-tiger"):
        for name in TIGER_SOURCE_RECORDS:
            previous = json.loads(git(product, "show", f"{base}:{name}"))
            if json.loads(git(product, "show", ":" + name)) != {**previous, "source": commit}:
                raise ValueError(f"Unexpected change to reviewed Tiger record: {name}")
    if repo.endswith("/tervory-window"):
        pin = json.loads(git(product, "show", ":cli-source.json"))
        previous_pin = json.loads(git(product, "show", base + ":cli-source.json"))
        if pin != {**previous_pin, "commit": commit}:
            raise ValueError("CLI repository or pin settings changed")
        source = pin["commit"]
    else:
        source = git(product, "show", ":" + str(VENDOR / "SOURCE")).decode().strip()
    if source != commit:
        raise ValueError("Prepared snapshot has the wrong Tank commit")
    remote = git(product, "ls-remote", "--heads", "origin", "refs/heads/" + BRANCH).split()
    parents = ["-p", base]
    previous = remote[0].decode() if remote else None
    if previous:
        git(product, "fetch", "origin", "refs/heads/" + BRANCH)
        old_source = git(product, "log", "-1", "--format=%s", previous).decode().strip()
        match = re.fullmatch(r"Re-vendor Tank ([0-9a-f]{40})", old_source)
        if not match:
            raise ValueError("Branch contains a commit outside the snapshot workflow")
        # A slower job must never replace a snapshot from a later main commit.
        git(Path(__file__).resolve().parents[2], "merge-base", "--is-ancestor", match[1], commit)
        parents += ["-p", previous]
    tree = git(product, "write-tree").decode().strip()
    if not previous or git(product, "rev-parse", previous + "^{tree}").decode().strip() != tree:
        new = git(product, "-c", "user.name=github-actions[bot]", "-c",
                  "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                  "commit-tree", tree, *parents, "-m", "Re-vendor Tank " + commit).decode().strip()
        git(product, "push", "origin", new + ":refs/heads/" + BRANCH)
    owner = repo.split("/")[0]
    query = ["gh", "api", "--method", "GET", f"repos/{repo}/pulls", "-f", "state=open",
             "-f", "base=" + default, "-f", f"head={owner}:{BRANCH}", "--jq", "map(.number)"]
    if subprocess.check_output(query).strip() == b"[]":
        subprocess.run(["gh", "pr", "create", "--repo", repo, "--head", BRANCH, "--base", default,
                        "--title", "Re-vendor Tank shared files",
                        "--body", "Verified by the product snapshot workflow. The branch records the exact Tank commit."], check=True)


if __name__ == "__main__":
    product, patch, repo, base, commit = sys.argv[1:]
    publish(Path(product), repo, base, commit, Path(patch).resolve())
