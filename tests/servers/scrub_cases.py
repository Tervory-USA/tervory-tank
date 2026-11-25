"""Sample log lines for the monitoring scrub (ops/servers/monitoring/config.alloy).

Every value here is fake. Key-shaped values are joined from two pieces at import time, the way
tests/test_secrets.py builds its own dummies, so that check (which fails on any committed
key-shaped literal) stays meaningful for real keys. Plain values use the "dummy" placeholder.

Each case: the line, the secrets that must not survive the scrub, and text that must survive.
Read by tests/test_servers_monitoring.py and by the CI end-to-end run (tests/servers/alloy_e2e.sh,
tests/servers/alloy_e2e_check.py).
"""
from __future__ import annotations

ANTHROPIC = "sk-ant-" + "api03-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
JWT = "eyJ" + "hbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZW5hbnQtMSJ9.c2lnbmF0dXJlLXZhbHVl"
GITHUB = "ghp" + "_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789ab"
STRIPE = "sk_" + "live_51HabcdefghijklmnopQRST"
AWS = "AKIA" + "IOSFODNN7EXAMPLE"
GRAFANA = "glc" + "_eyJvIjoiMTIzNDU2NyIsIm4iOiJ0ZXN0In0="
SLACK = "xox" + "b-1234567890-abcdefghij"
AGE = "AGE-SECRET-" + "KEY-1" + "Q" * 58
PEM = "-----BEGIN OPENSSH " + "PRIVATE KEY-----"

CASES: list[dict] = [
    {"line": 'INFO: 172.18.0.5:41234 - "GET /v1/models HTTP/1.1" 200 OK',
     "secrets": [], "keep": ['GET /v1/models HTTP/1.1" 200 OK']},
    {"line": f"outgoing request headers={{'Authorization': 'Bearer {ANTHROPIC}', 'Accept': 'application/json'}}",
     "secrets": [ANTHROPIC], "keep": ["'Accept': 'application/json'"]},
    {"line": "Authorization: Basic dGVydm9yeTpodW50ZXIy",
     "secrets": ["dGVydm9yeTpodW50ZXIy"], "keep": ["Authorization"]},
    {"line": "proxy-authorization: Token 9f8e7d6c5b4a3f2e1d0c",
     "secrets": ["9f8e7d6c5b4a3f2e1d0c"], "keep": []},
    {"line": f'{{"authorization": "bearer {JWT}", "path": "/v1/chat"}}',
     "secrets": [JWT], "keep": ['"path": "/v1/chat"']},
    {"line": "connecting to postgresql://agent_rig:Zx9-very-secret-pw@postgres:5432/tervory?sslmode=require",
     "secrets": ["Zx9-very-secret-pw"], "keep": ["agent_rig", "@postgres:5432/tervory"]},
    {"line": "settings loaded api_key=tvk-dummy-0123456789abcdef password=dummy-hunter2 region=us-east",
     "secrets": ["tvk-dummy-0123456789abcdef", "dummy-hunter2"], "keep": ["region=us-east"]},
    {"line": "X-Tank-Key: tank-key-ABCDEF0123456789 received",
     "secrets": ["tank-key-ABCDEF0123456789"], "keep": ["received"]},
    {"line": '{"x-api-key": "abc123def456ghi789", "client_secret": "cs-0000-1111-2222", "prompt_tokens": 17}',
     "secrets": ["abc123def456ghi789", "cs-0000-1111-2222"], "keep": ['"prompt_tokens": 17']},
    {"line": "Cookie: tervory_session=s3ss10n-v4lue; csrftoken=Csrf0987654321",
     "secrets": ["s3ss10n-v4lue", "Csrf0987654321"], "keep": []},
    {"line": "GET /download?file=report.pdf&X-Amz-Signature=abcdef0123456789abcdef&token=qwertyuiop12345 HTTP/1.1",
     "secrets": ["abcdef0123456789abcdef", "qwertyuiop12345"], "keep": ["file=report.pdf"]},
    {"line": f"using github token {GITHUB} for clone", "secrets": [GITHUB], "keep": ["for clone"]},
    {"line": f"billing client ready, stripe {STRIPE}", "secrets": [STRIPE], "keep": ["billing client ready, stripe"]},
    {"line": f"aws key {AWS} grafana {GRAFANA} slack {SLACK}", "secrets": [AWS, GRAFANA, SLACK], "keep": ["aws key"]},
    {"line": f"age identity {AGE} loaded", "secrets": [AGE], "keep": ["age identity"]},
    {"line": f"key file: {PEM} b3BlbnNzaC1rZXktdjEAAAAA", "secrets": ["b3BlbnNzaC1rZXktdjEAAAAA"], "keep": ["key file:"]},
    {"line": "LiteLLM: Proxy initialized with model_list of 42 models, max_tokens=4096",
     "secrets": [], "keep": ["max_tokens=4096", "42 models"]},
]
