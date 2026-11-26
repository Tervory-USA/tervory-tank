"""Build and start three non-root images with no network or provider credentials.

Tiger's browser image (the fourth until it moved) has the same check in tervory-tiger's check.yml.
"""

import json
from pathlib import Path
import subprocess
import tempfile
import time
from uuid import uuid4

import yaml
from engine_gateway_smoke import config as engine_config

ROOT = Path(__file__).resolve().parents[2]


def command(*args, capture=False):
    return subprocess.run(args, cwd=ROOT, check=True, text=True,
                          stdout=subprocess.PIPE if capture else None).stdout


def main():
    with tempfile.TemporaryDirectory(prefix="rls-images-") as folder:
        temp = Path(folder)
        config = yaml.safe_load((ROOT / "searxng/settings.yml").read_text())
        # The real image keeps Ferry/Tor. Offline smoke never connects to it.
        config["outgoing"]["using_tor_proxy"] = False
        config["outgoing"]["proxies"] = {}
        (temp / "searxng.yml").write_text(yaml.safe_dump(config))
        (temp / "litellm.yml").write_text(yaml.safe_dump(engine_config()))
        temp.chmod(0o755)
        for path in temp.iterdir():
            path.chmod(0o644)
        for service, port, path in [("litellm", 4000, "/health/liveliness"),
                                    ("searxng", 8080, "/healthz"),
                                    ("site", 3000, "/")]:
            image = f"tervory-rls-{service}:test"
            command("docker", "build", "--memory=1g", "-t", image, service)
            name = "rls-smoke-" + service + "-" + uuid4().hex[:10]
            options = ["docker", "run", "-d", "--name", name, "--network", "none", "--memory=1g", "--cpus=1"]
            if service == "litellm":
                # Documented upstream LOCAL mode avoids creating/handling a key.
                # Not baked into an image, compose or any production environment.
                options += ["-e", "LITELLM_DANGEROUSLY_PERMIT_WEAK_OR_UNSET_MASTER_KEY=true",
                            "-e", "LITELLM_LOCAL_MODEL_COST_MAP=True",
                            "-e", "LANGFUSE_ENABLED=true", "-e", "LANGFUSE_TENANT_PROJECTS=not-json",
                            "-v", f"{temp / 'litellm.yml'}:/tmp/offline.yml:ro",
                            "-v", f"{ROOT / 'tests/tenant_rls/engine_gateway_smoke.py'}:/tmp/engine_gateway_smoke.py:ro",
                            "-v", f"{ROOT / 'tests/tank_routing/litellm_probe.py'}:/tmp/litellm_probe.py:ro",
                            "-v", f"{ROOT / 'tank/gateway_contracts/maker_headers.py'}:/tmp/maker_headers.py:ro"]
            if service == "searxng":
                options += ["-v", f"{temp / 'searxng.yml'}:/etc/searxng/settings.yml:ro"]
            options += [image]
            if service == "litellm":
                options += ["--config", "/tmp/offline.yml", "--port", "4000"]
            command(*options)
            try:
                url = f"http://127.0.0.1:{port}{path}"
                if service == "site":
                    probe = ["node", "-e", "if(process.getuid()===0)process.exit(1);"
                             "require('fs').accessSync('/data',require('fs').constants.W_OK);"
                             f"fetch({json.dumps(url)}).then(r=>{{if(!r.ok)process.exit(1);"
                             "console.log('uid',process.getuid(),'health',r.status)})"]
                else:
                    python = "/usr/local/searxng/.venv/bin/python" if service == "searxng" else "python"
                    probe = [python, "-c", "import os,urllib.request; assert os.getuid()!=0; "
                             f"print('uid',os.getuid(),'health',urllib.request.urlopen({url!r},timeout=3).status)"]
                for attempt in range(90):
                    result = subprocess.run(["docker", "exec", name, *probe], capture_output=True, text=True)
                    if result.returncode == 0:
                        print(service + ": " + result.stdout.strip(), flush=True)
                        break
                    if attempt == 89:
                        raise RuntimeError(service + " failed its offline non-root health check")
                    time.sleep(0.5)
                if service == "litellm":
                    command("docker", "exec", name, "python", "/tmp/maker_headers.py")
                    command("docker", "exec", name, "python", "/tmp/engine_gateway_smoke.py", "http://127.0.0.1:4000")
                    assert "local rung offline" in command("docker", "logs", name, capture=True)
            finally:
                command("docker", "rm", "-f", "-v", name)


if __name__ == "__main__":
    main()
