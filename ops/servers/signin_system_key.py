"""The sign-in's ops key: an RSA-2048 key derived from TRIGGER_SIGNIN_MASTERKEY.

14 Dec 2026: Server A's sign-in started on an empty database and nobody held an admin
credential for it. The sign-in lets its runtime config name "system users" by public key
(SystemAPIUsers). server-release puts this key's public half there (TRIGGER_SIGNIN_SYSTEM_KEY_DATA);
the signin-setup workflow derives the same private half to sign its short-lived tokens. Anyone
holding the master key already holds the whole sign-in, so this adds no new secret to keep.
Pure Python (the release imports it without extra packages). Never prints the private half.
"""
from __future__ import annotations

import base64
import hashlib
import hmac

LABEL = b"tervory trigger-signin system user tervory-ops v1"
USER = "tervory-ops"
E = 65537
SMALL_PRIMES = [p for p in range(3, 2000) if all(p % d for d in range(2, int(p ** 0.5) + 1))]


class _Stream:
    """Deterministic bytes: SHAKE-256 of the HMAC seed, read in order."""

    def __init__(self, seed: bytes):
        self.seed, self.counter = seed, 0

    def read(self, n: int) -> bytes:
        self.counter += 1
        return hashlib.shake_256(self.seed + self.counter.to_bytes(8, "big")).digest(n)


def _probable_prime(n: int, stream: _Stream) -> bool:
    if any(n % p == 0 for p in SMALL_PRIMES):
        return n in SMALL_PRIMES
    d, s = n - 1, 0
    while d % 2 == 0:
        d, s = d // 2, s + 1
    for _ in range(40):
        a = 2 + int.from_bytes(stream.read(128), "big") % (n - 3)
        x = pow(a, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(s - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def _prime(stream: _Stream) -> int:
    while True:
        candidate = int.from_bytes(stream.read(128), "big") | (0b11 << 1022) | 1
        if (candidate - 1) % E and _probable_prime(candidate, stream):
            return candidate


def numbers(masterkey: str) -> tuple[int, int, int, int]:
    """(n, d, p, q) for the master key; the same every time."""
    key = masterkey.strip()
    if len(key) < 16:
        raise ValueError("TRIGGER_SIGNIN_MASTERKEY is missing")
    stream = _Stream(hmac.new(key.encode(), LABEL, hashlib.sha256).digest())
    p = _prime(stream)
    q = _prime(stream)
    while q == p:
        q = _prime(stream)
    p, q = max(p, q), min(p, q)
    d = pow(E, -1, (p - 1) * (q - 1))
    return p * q, d, p, q


def _der_len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    body = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(body)]) + body


def _der(tag: int, body: bytes) -> bytes:
    return bytes([tag]) + _der_len(len(body)) + body


def _der_int(value: int) -> bytes:
    body = value.to_bytes(value.bit_length() // 8 + 1, "big")
    return _der(0x02, body)


def public_pem(masterkey: str) -> str:
    n = numbers(masterkey)[0]
    rsa_key = _der(0x30, _der_int(n) + _der_int(E))
    algorithm = _der(0x30, _der(0x06, bytes.fromhex("2a864886f70d010101")) + b"\x05\x00")
    spki = _der(0x30, algorithm + _der(0x03, b"\x00" + rsa_key))
    lines = base64.b64encode(spki).decode()
    body = "\n".join(lines[i:i + 64] for i in range(0, len(lines), 64))
    return f"-----BEGIN PUBLIC KEY-----\n{body}\n-----END PUBLIC KEY-----\n"


def key_data(masterkey: str) -> str:
    """The runtime config's KeyData: the public PEM, base64-encoded."""
    return base64.b64encode(public_pem(masterkey).encode()).decode()
