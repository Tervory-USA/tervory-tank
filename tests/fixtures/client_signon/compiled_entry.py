"""Exercise the built Next application against a loopback-only Tank registration fixture."""
import json
import os
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx


def check():
    fixtures = Path(__file__).resolve().parent
    workspace = fixtures.parents[2] / "workspace"
    fixture = json.loads((fixtures / "registration.json").read_text())
    words = json.loads((fixtures / "browser.json").read_text())
    submitted = []

    class TankFixture(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, data):
            body = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.path != "/v1/workspace/registration":
                return self.reply(404, {})
            assert json.loads(self.rfile.read(int(self.headers["content-length"]))) == fixture["admin"]
            submitted.append(self.headers["x-signon-address"])
            self.reply(202, {"key": "signon.check_email"})

        def do_GET(self):
            if self.path != "/v1/trigger-signin/config":
                return self.reply(404, {})
            self.reply(200, {"regions": {"us-east": {"issuer": "https://auth.tervory.com", "client_id": "30002",
                "workspace_client_id": "30002", "project_id": "30001", "organisations": {}, "founders": []}}})

    with ThreadingHTTPServer(("127.0.0.1", 0), TankFixture) as server, socket.socket() as available:
        available.bind(("127.0.0.1", 0))
        port = available.getsockname()[1]
        available.close()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "NEXT_TELEMETRY_DISABLED": "1",
               "CLIENT_SIGNON_REGISTRATION_ENABLED": "true", "TANK_URL": f"http://127.0.0.1:{server.server_port}",
               "CLIENT_SIGNON_APPROVED_WORDING": json.dumps({"signon." + key: value for key, value in words.items()}),
               "TANK_API_KEY": "offline-app", "TRIGGER_SIGNIN_WORKSPACE_SECRET": "offline-session",
               "CLIENT_SIGNON_INGRESS_KEY": "offline-ingress", "TANK_CONTENT_API_KEY_US": ""}
        process = subprocess.Popen(["node_modules/.bin/next", "start", "-H", "127.0.0.1", "-p", str(port)],
                                   cwd=workspace, env=env)
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"host": "app.tervory.com"}, trust_env=False) as client:
                for _ in range(100):
                    try:
                        reply = client.get("/sign-up")
                        break
                    except httpx.ConnectError:
                        if process.poll() is not None:
                            raise RuntimeError("Compiled Workspace exited before sign-up") from None
                        time.sleep(0.15)
                else:
                    raise TimeoutError("Compiled Workspace did not start")
                assert reply.status_code == 200 and words["submit"] in reply.text
                headers = {"origin": "https://app.tervory.com", "cf-connecting-ip": fixture["addresses"][0]}
                assert client.post("/sign-up/submit", headers=headers, json=fixture["admin"]).status_code == 403
                headers["x-signon-ingress"] = env["CLIENT_SIGNON_INGRESS_KEY"]
                reply = client.post("/sign-up/submit", headers=headers, json=fixture["admin"])
                assert reply.status_code == 202 and reply.json() == {"key": "signon.check_email"}
                assert submitted == [fixture["addresses"][0]]
        finally:
            process.terminate()
            process.wait(timeout=8)
            server.shutdown()


if __name__ == "__main__":
    check()
    print("Compiled Workspace registration passed.")
