"""Local SMTP catcher for offline alert-email tests; never external mail.

Used by tests/acceptance/test_market_lab.py. Tiger's own copy moved with
tests/test_tiger_alert_email.py to Tervory-AI/tervory-tiger.
"""
import smtplib
import socket
import ssl
from email import policy
from email.parser import BytesParser

import pytest
from aiosmtpd.controller import Controller

from agents.rig.rigbox.reserve import SmtpMailer


class Catcher:
    def __init__(self):
        self.messages = []
        self.reject = False
        self.bad_quit = False
        self.tls_calls = 0

    async def handle_DATA(self, server, session, envelope):
        if self.reject:
            return "451 Offline fixture rejects this attempt"
        self.messages.append(
            BytesParser(policy=policy.default).parsebytes(envelope.original_content)
        )
        return "250 Stored by offline fixture"

    async def handle_QUIT(self, server, session, envelope):
        return "451 Offline fixture lost final response" if self.bad_quit else "221 Bye"


@pytest.fixture
def catcher(monkeypatch):
    handler = Catcher()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = Controller(handler, hostname="127.0.0.1", port=port)
    server.start()

    # No certificate/private-key creation. Only STARTTLS is stubbed on the local
    # catcher; the unchanged Rig mailer still creates a verifying SSL context.
    def local_starttls(client, *, context):
        assert client._host == "127.0.0.1"
        assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
        handler.tls_calls += 1
        return 220, b"Local fixture TLS boundary"

    monkeypatch.setattr(smtplib.SMTP, "starttls", local_starttls)
    handler.transport = SmtpMailer("127.0.0.1", port, "", "", "tiger@example.test")
    try:
        yield handler
    finally:
        server.stop()
