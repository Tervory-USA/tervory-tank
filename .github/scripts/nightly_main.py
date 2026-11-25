"""Plan nightly CI and reconcile its single incident. dry-run only reads GitHub."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

WORKFLOW = "nightly-main.yml"
MARKER = "<!-- tervory:nightly-main -->"
REPO = "repos/{owner}/{repo}"  # gh resolves this from the checkout or GH_REPO.


def gh(*args: str, payload: dict | None = None) -> str:
    return subprocess.run(
        ["gh", *args], input=json.dumps(payload) if payload is not None else None,
        text=True, stdout=subprocess.PIPE, check=True,
    ).stdout


def pages(path: str, key: str | None = None) -> list[dict]:
    query = f".{key}[]" if key else ".[]"
    records = gh("api", "--paginate", f"{REPO}/{path}", "--jq", query + " | @json")
    return [json.loads(line) for line in records.splitlines()]


def last_green() -> str:
    runs = json.loads(gh("api", f"{REPO}/actions/workflows/{WORKFLOW}/runs"
                         "?branch=main&status=success&per_page=1"))
    return next((run["head_sha"] for run in runs["workflow_runs"]), "")


def plan(head: str, green: str) -> bool:
    run = head != green
    print(f"main {head}; last green {green or 'none'}")
    print("Run the full PR CI workflow." if run else "Skip the suite. Main is unchanged.")
    return run


def test_names(folder: Path) -> set[str]:
    names = set()
    for file in folder.rglob("*.xml"):
        for case in ET.parse(file).iter("testcase"):
            tags = ("failure", "error", "skipped") if file.name == "command-acceptance.xml" else ("failure", "error")
            if any(case.find(tag) is not None for tag in tags):
                names.add("::".join(filter(None, (case.get("classname"), case.get("name")))))
    for file in folder.rglob("*.json"):
        result = json.loads(file.read_text())
        names.update(node for node, status in result.get("cases", {}).items() if status != "PASS")
        names.update(result.get("collection_errors", []))
    return names


def logged_test_names(job_id: int) -> set[str]:
    # unittest and Node checks don't write JUnit. Keep identifiers only.
    log = gh("api", f"{REPO}/actions/jobs/{job_id}/logs")
    names = set(re.findall(r"(?m)^\S+ (?:FAIL|ERROR): (\w+ \([\w.]+\))", log))
    names.update(re.findall(r"(?m)^\S+ (?:FAILED|ERROR) ([^\s]+::[^\s]+)", log))
    names.update(re.findall(r"(?m)^\S+ \s*at [^\n]*?/(tests/[\w./-]+\.[cm]?js):\d+", log))
    return names


def failure_report(run_id: str, url: str, green: str, head: str) -> tuple[str, str]:
    jobs = pages(f"actions/runs/{run_id}/jobs?filter=latest&per_page=100", "jobs")
    failed = [job for job in jobs if job["conclusion"] not in (None, "success", "skipped", "neutral")
              and job["name"].rsplit(" / ", 1)[-1] != "ci-ok"]
    artifacts = pages(f"actions/runs/{run_id}/artifacts?per_page=100", "artifacts")
    available = {item["name"] for item in artifacts if not item["expired"]}
    names, details, tests = [], [], []
    for job in failed:
        name = job["name"].rsplit(" / ", 1)[-1]
        names.append(name)
        steps = [s["name"] for s in job["steps"] if s["conclusion"] in ("failure", "timed_out", "cancelled")]
        details.append(f"- [{name}]({job['html_url']}) — {', '.join(steps) or job['conclusion']}")
        shard = name.replace(" (", "-").removesuffix(")")
        artifact = f"nightly-tests-{shard}-{job['run_attempt']}"
        cases = set()
        try:
            if artifact in available:
                with tempfile.TemporaryDirectory() as folder:
                    gh("run", "download", run_id, "--name", artifact, "--dir", folder)
                    cases = test_names(Path(folder))
            if not cases:
                cases = logged_test_names(job["id"])
        except (subprocess.CalledProcessError, ET.ParseError, json.JSONDecodeError):
            details.append("  Test evidence was unavailable for this job.")
        tests.extend(f"    {name}: {case}" for case in sorted(cases))

    merges = "No earlier green night is recorded."
    if green:
        history = subprocess.check_output(
            ["git", "log", "--first-parent", "--merges", "--format=%h %s", f"{green}..{head}"],
            text=True,
        ).splitlines()
        merges = "\n".join("    " + line for line in history) or "No merges."
        merges = f"[Compare {green[:8]} to {head[:8]}]({url}/compare/{green}...{head})\n\n" + merges[:15000]
    run_link = f"[Nightly run]({url}/actions/runs/{run_id}) at `{head}`"
    failures = "\n".join(tests)
    if len(failures) > 40000:
        failures = failures[:40000] + "\n\nSee the run artifacts for the remaining names."
    body = "\n\n".join([MARKER, run_link, "### Failed jobs and steps", "\n".join(details) or run_link,
                        "### Failing tests", failures or "No test case was reported. See the failed steps above.",
                        "### Merges since the last green night", merges])
    return ("Main is red: " + (", ".join(names) or "nightly CI"))[:250], body


def reconcile(incident: dict | None, failure: tuple[str, str] | None) -> None:
    if failure is None:
        if incident and incident["state"] == "open":
            gh("api", "--method", "PATCH", f"{REPO}/issues/{incident['number']}", "--input", "-",
               payload={"state": "closed", "state_reason": "completed"})
        return
    title, body = failure
    fields = {"title": title, "body": body}
    if incident:
        gh("api", "--method", "PATCH", f"{REPO}/issues/{incident['number']}", "--input", "-",
           payload={**fields, "state": "open"})
    else:
        gh("api", "--method", "POST", f"{REPO}/issues", "--input", "-", payload=fields)


def report() -> None:
    issues = pages("issues?creator=github-actions%5Bbot%5D&state=all&per_page=100")
    incident = next((issue for issue in issues if "pull_request" not in issue
                     and (issue.get("body") or "").startswith(MARKER)), None)
    failure = None
    if os.environ["SUITE_RESULT"] != "success":
        failure = failure_report(os.environ["GITHUB_RUN_ID"],
                                 f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}",
                                 os.environ["LAST_GREEN"], os.environ["GITHUB_SHA"])
    reconcile(incident, failure)


def main(command: str) -> None:
    if command == "dry-run":
        head = gh("api", f"{REPO}/branches/main", "--jq", ".commit.sha").strip()
        workflows = pages("actions/workflows?per_page=100", "workflows")
        deployed = any(w["path"] == f".github/workflows/{WORKFLOW}" for w in workflows)
        if plan(head, last_green() if deployed else ""):
            print("On failure, open or update the main incident. On success, close any open incident.")
    elif command == "plan":
        green = last_green()
        run = plan(os.environ["GITHUB_SHA"], green)
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            print(f"run={str(run).lower()}\ngreen={green}", file=out)
    elif command == "report":
        report()
    else:
        raise SystemExit("expected plan, report or dry-run")


if __name__ == "__main__":
    main(*sys.argv[1:])
