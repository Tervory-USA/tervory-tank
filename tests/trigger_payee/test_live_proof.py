import importlib.util
from pathlib import Path
from uuid import uuid4


def test_release_check_requires_positive_evidence_from_named_tenant(monkeypatch):
    script = Path(__file__).parents[2] / ".github/scripts/payee_audit_proof.py"
    monkeypatch.syspath_prepend(str(script.parent))
    spec = importlib.util.spec_from_file_location("payee_audit_proof", script)
    proof = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(proof)
    tenant, credential = str(uuid4()), uuid4().hex
    monkeypatch.setenv("TRIGGER_PAYEE_PROOF_TENANT", tenant)
    monkeypatch.setenv("TRIGGER_PAYEE_PROOF_TOKEN", credential)
    monkeypatch.setenv("TANK_URL", "https://za.tervory.com")
    evidence = {"tenant_id": tenant, "verified": True}
    status = 200
    calls = []

    def transport(key, *, credential_header):
        assert key == credential and credential_header == "X-Payee-Audit"

        def read(method, path, body):
            assert method == "GET" and path == "/v1/trigger/crm/payee/audit/proof" and body is None
            calls.append(path)
            return status, evidence

        return read

    monkeypatch.setattr(proof, "fetch", transport)
    assert proof.verify()
    for key, value in (("tenant_id", str(uuid4())), ("verified", 1), ("account", uuid4().hex)):
        evidence = {"tenant_id": tenant, "verified": True, key: value}
        assert not proof.verify()
    status = 302
    assert not proof.verify()
    monkeypatch.setenv("TANK_URL", "https://example.invalid")
    assert not proof.verify() and len(calls) == 5
