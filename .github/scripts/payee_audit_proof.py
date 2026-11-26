"""Read only the configured store's payee attestation after an approved deployment."""

import http.client
import json
import os
import re
from uuid import UUID


def verify():
    token = os.environ.get("TRIGGER_PAYEE_PROOF_TOKEN", "")
    # The existing CLI credential specifies its home box and tenant. Fail before sending
    # it if the selected store differs, and never follow a redirect with its credential.
    match = re.fullmatch(r"tv1\.(us-east|za)\.([0-9a-f]{32})\.[A-Za-z0-9_-]{43}", token)
    tenant = UUID(os.environ.get("TRIGGER_PAYEE_PROOF_TENANT", ""))
    if not match or UUID(match[2]) != tenant:
        return False
    host = {"us-east": "tank.tervory.com", "za": "za.tervory.com"}[match[1]]
    conn = http.client.HTTPSConnection(host, timeout=30)
    try:
        conn.request("GET", "/v1/trigger/crm/payee/audit/proof", headers={"Authorization": "Bearer " + token})
        response = conn.getresponse()
        return response.status == 200 and json.loads(response.read(512)) == {"tenant_id": str(tenant), "verified": True}
    finally:
        conn.close()


if __name__ == "__main__":
    try:
        passed = verify()
    except (ValueError, OSError, http.client.HTTPException):
        passed = False
    if not passed:
        raise SystemExit("The configured store's payee audit could not be verified.")
    print("Verified the configured store's effective payee and cooling period.")
