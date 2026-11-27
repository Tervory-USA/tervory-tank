"""Read only the configured store's bank-transfer proof after an approved deployment."""

import http.client
import os
from uuid import UUID

from engine_live_proof import fetch


def verify():
    token = os.environ.get("TRIGGER_BANK_TRANSFER_PROOF_TOKEN", "")
    tenant = UUID(os.environ.get("TRIGGER_BANK_TRANSFER_PROOF_TENANT", ""))
    origin = os.environ.get("TANK_URL") or "https://tank.tervory.com"
    if not token or origin not in {"https://tank.tervory.com", "https://za.tervory.com"}:
        return False
    read = fetch(token, credential_header="X-Bank-Transfer-Audit")
    status, evidence = read("GET", "/v1/trigger/crm/bank-transfer/audit/proof", None)
    return (status == 200 and isinstance(evidence, dict) and set(evidence) == {"tenant_id", "verified"}
            and evidence["tenant_id"] == str(tenant) and evidence["verified"] is True)


if __name__ == "__main__":
    try:
        passed = verify()
    except (ValueError, OSError, http.client.HTTPException):
        passed = False
    if not passed:
        raise SystemExit("The configured store's bank-transfer payment could not be verified.")
    print("Verified a real bank-transfer credit, matched from the store's statement and delivered to its room.")
