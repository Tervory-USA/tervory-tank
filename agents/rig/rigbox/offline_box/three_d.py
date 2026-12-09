"""3D from local files (rigbox/three_d/offline format): approved models only, checked on every read.

A store's pack lists models its people already approved online, with their
checked reports, and the attachment points saved on approved fits. Nothing is
generated, reviewed or approved on the box; the existing Engine serves it.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

from rigbox.three_d.contracts import Finishes, Report


class PackError(RuntimeError):
    pass


def _load(path: Path) -> dict[str, Any]:
    try:
        pack = json.loads(path.read_text())
        models = pack["models"]
        mounts = pack.get("mounts", [])
        if not isinstance(models, list) or not isinstance(mounts, list):
            raise ValueError
        checked = []
        for row in models:
            file = path.parent / str(row["file"])
            if file.resolve().parent != path.parent.resolve():
                raise ValueError  # Files stay beside the pack; no traversal.
            report = Report.model_validate(row["report"]).model_dump(mode="json")
            checked.append({"id": str(UUID(str(row["id"]))), "product_id": str(row["product_id"]),
                            "status": "approved", "report": report, "file": file})
        finishes = pack.get("finishes", {})
        if not isinstance(finishes, dict):
            raise ValueError
        finishes = {str(product): Finishes.model_validate({"product_id": str(product), "finishes": rows})
                    .model_dump(mode="json")["finishes"] for product, rows in finishes.items()}
        return {"enabled": pack.get("enabled") is True, "models": checked, "finishes": finishes,
                "mounts": [{"part": str(m["part"]), "target": str(m["target"]),
                            "mount_points": {"centre": str(m["centre_anchor"]), "part": str(m["part_anchor"])}}
                           for m in mounts]}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise PackError("3D pack is not valid") from exc


class LocalThreeD:
    """The Engine's store interface over local packs, per store."""

    def __init__(self, catalogue_store: Any, packs: dict[str, Path]) -> None:
        self.catalogue_store = catalogue_store
        self.packs = {str(UUID(str(tenant))): _load(Path(path)) for tenant, path in packs.items()}

    def _pack(self, tenant: str) -> dict[str, Any]:
        return self.packs.get(str(UUID(str(tenant))), {"enabled": False, "models": [], "mounts": []})

    async def entitlement(self, tenant):
        pack = self._pack(tenant)
        return {"enabled": pack["enabled"], "price_amount": None, "currency": "USD"} if pack["models"] else None

    async def approved(self, tenant, product_id):
        return next((dict(m) for m in self._pack(tenant)["models"] if m["product_id"] == product_id), None)

    async def job(self, tenant, job_id):
        return next((dict(m) for m in self._pack(tenant)["models"] if m["id"] == str(job_id)), None)

    async def mounts(self, tenant, part, centre, family):
        # Attachment points apply only while the fit itself is approved in this store's catalogue.
        fits = [f for f in await self.catalogue_store.fits(tenant) if f.get("approved")
                and f.get("part_sku") == part
                and (f.get("fits_sku") == centre or (not f.get("fits_sku") and family and f.get("fits_family") == family))]
        points = {(m["part"], m["target"]): m["mount_points"] for m in self._pack(tenant)["mounts"]}
        return [{"rule": f.get("rule") or {}, "mount_points": points[(part, f.get("fits_sku") or f.get("fits_family"))]}
                for f in fits if (part, f.get("fits_sku") or f.get("fits_family")) in points]

    async def finishes(self, tenant, product_id):
        # Finishes are set online; a box pack can carry them per product (optional).
        return [dict(f) for f in self._pack(tenant).get("finishes", {}).get(str(product_id), [])]

    async def kiosk(self, tenant, kiosk_id, reset=False):
        # Remote reset needs a connection: Start again on the terminal still clears locally.
        return 0


class LocalAssets:
    def __init__(self, three_d: LocalThreeD) -> None:
        self.three_d = three_d

    async def get(self, tenant, job_id):
        row = await self.three_d.job(tenant, job_id)
        if row is None:
            raise PackError("no model")
        return row["file"].read_bytes()
