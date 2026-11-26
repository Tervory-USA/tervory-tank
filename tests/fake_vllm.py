"""A fake vLLM OpenAI-compatible server for offline tests (no GPU, no model, no network).

It speaks the parts of vLLM that Tervor serving uses: a bearer key, GET /health, GET /v1/models
(the base plus every loaded LoRA adapter, with its parent), POST /v1/load_lora_adapter and
/v1/unload_lora_adapter (runtime LoRA updating), and the chat completion route, which answers
only for the base or a loaded adapter and returns 404 for anything else, as vLLM does.
"""
from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class FakeVllm:
    def __init__(self, root: Path, key: str = "fixture-key", base: str = "tervor-base", answer: str = "billing") -> None:
        # Like vLLM on the GPU server, adapters load only from the artifacts folder.
        self.root = os.path.realpath(root)
        self.key, self.base, self.answer = key, base, answer
        self.adapters: dict[str, str] = {}
        self.calls: list[tuple[str, str, dict]] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, code: int, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _body(self) -> dict:
                length = int(self.headers.get("Content-Length") or 0)
                return json.loads(self.rfile.read(length) or b"{}")

            def _authorised(self) -> bool:
                if self.headers.get("Authorization") != f"Bearer {fake.key}":
                    self._send(401, {"error": "Unauthorized"})
                    return False
                return True

            def do_GET(self) -> None:
                fake.calls.append(("GET", self.path, {}))
                if self.path == "/health":
                    return self._send(200, {})
                if not self._authorised():
                    return
                if self.path == "/v1/models":
                    data = [{"id": fake.base, "object": "model", "root": "/artifacts/base", "parent": None}]
                    data += [{"id": name, "object": "model", "root": path, "parent": fake.base}
                             for name, path in sorted(fake.adapters.items())]
                    return self._send(200, {"object": "list", "data": data})
                self._send(404, {"error": "Not Found"})

            def do_POST(self) -> None:
                body = self._body()
                fake.calls.append(("POST", self.path, body))
                if not self._authorised():
                    return
                if self.path == "/v1/load_lora_adapter":
                    name, path = body.get("lora_name"), os.path.realpath(str(body.get("lora_path", "")))
                    if name in fake.adapters:
                        return self._send(400, {"error": f"The lora adapter '{name}' has already been loaded."})
                    if not path.startswith(fake.root + os.sep):
                        return self._send(400, {"error": "Adapters load only from the artifacts folder"})
                    if not os.path.isfile(os.path.join(path, "adapter_config.json")):
                        return self._send(400, {"error": "No adapter found"})
                    fake.adapters[name] = path
                    return self._send(200, {"message": f"Success: LoRA adapter '{name}' added successfully."})
                if self.path == "/v1/unload_lora_adapter":
                    name = body.get("lora_name")
                    if fake.adapters.pop(name, None) is None:
                        return self._send(404, {"error": f"The lora adapter '{name}' cannot be found."})
                    return self._send(200, {"message": f"Success: LoRA adapter '{name}' removed successfully."})
                if self.path.startswith("/v1/"):  # the chat completion route Tank's call arrives on
                    model = body.get("model")
                    if model != fake.base and model not in fake.adapters:
                        return self._send(404, {"error": {"message": f"The model `{model}` does not exist.",
                                                          "type": "NotFoundError", "code": 404}})
                    return self._send(200, {"id": "cmpl-fixture", "object": "chat.completion", "model": model,
                                            "choices": [{"index": 0, "finish_reason": "stop",
                                                         "message": {"role": "assistant", "content": fake.answer}}],
                                            "usage": {"prompt_tokens": 20, "completion_tokens": 1, "total_tokens": 21}})
                self._send(404, {"error": "Not Found"})

            def log_message(self, *args) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
