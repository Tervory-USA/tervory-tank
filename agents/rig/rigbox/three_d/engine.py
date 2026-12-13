"""RIG-5 orchestration. Trust the catalogue's fits, never the browser's assembly."""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import struct
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit
from uuid import UUID

from rigbox.logic import _tiers, fitting_parts, public_product, reprice, rule_matches
from rigbox.service import RigError
from .contracts import Assembly, Finishes, Job, Report, Review, STUDIO_TYPES
from .forge import photo_sources


log = logging.getLogger(__name__)


def model_base(environ=None):
    """Where shoppers' browsers fetch approved models: the Workspace edge on Cloudflare
    (for example https://app.tervory.com/rig-models). Empty keeps Rig's own route."""
    value = (os.environ if environ is None else environ).get("RIG_3D_MODEL_BASE", "").strip().rstrip("/")
    if not value:
        return ""
    parts = urlsplit(value)
    if (parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.query
            or parts.fragment or not re.fullmatch(r"(/[A-Za-z0-9._-]+)*", parts.path)):
        raise ValueError("RIG_3D_MODEL_BASE must be an https address with no query.")
    return value


def fail(message, status=422):
    raise RigError("three_d", message, status)


class Engine:
    def __init__(self, store, catalogue, forge, assets, *, sample=False):
        self.store, self.catalogue, self.forge, self.assets = store, catalogue, forge, assets
        self.sample = sample
        try:
            self.model_base = model_base()
        except ValueError:
            log.warning("rig 3d: RIG_3D_MODEL_BASE is not a valid https address; using Rig's own route")
            self.model_base = ""
        # Digests already copied to the cloud prefix by this process. Objects are
        # content-addressed and immutable, so a remembered digest never goes stale.
        self.published: set[str] = set()
        from rigbox.savings import measured
        for name in ('submit', 'approve', 'mount_points', 'assembly'):
            setattr(self, name, measured(catalogue, 'rig.3d.' + name, getattr(self, name)))

    async def capabilities(self, tenant):
        row = await self.store.entitlement(tenant)
        enabled = bool(row and row["enabled"])
        return {"rig_3d": enabled, "sample": self.sample, "photo_sources": photo_sources(),
                "valid_until": int(time.time()) + 300 if enabled else 0,
                "billing": {"name": "3D product views", "enabled": enabled,
                            "price": None if not row or row["price_amount"] is None else
                            {"amount": float(row["price_amount"]), "currency": row["currency"]}}}

    async def require(self, tenant):
        if not (await self.capabilities(tenant))["rig_3d"]:
            fail("3D is not included for this shop.", 403)

    async def submit(self, tenant, job: Job):
        await self.require(tenant)
        if UUID(str(tenant)) != job.tenant_id:
            fail("This request belongs to another shop.", 403)
        if job.capture_provenance and getattr(self, "capture_evidence_kind", None) != job.capture_provenance.evidence_kind:
            fail("Use the private capture handoff consumer.", 409)
        await self.catalogue.product(tenant, job.product_id)
        previous = await self.store.job(tenant, job.id)
        if previous and Job.model_validate(previous["request"]) != job:
            fail("Use a new job identifier for a different input.", 409)
        if previous and previous["status"] not in {"queued", "running"}:
            return self.job_view(previous)
        # Job id is the idempotency key on both sides. An uncertain submission
        # may be retried with exactly the same request, never with a new id.
        result = await self.forge.submit(job)
        if result.id != job.id or result.tenant_id != job.tenant_id:
            fail("The model service returned the wrong job.", 502)
        await self.store.create(job)
        if result.progress:
            await self.store.record_progress(tenant, job.id, [row.model_dump(mode='json') for row in result.progress])
        if result.status == "failed":
            await self.store.finish(tenant, job.id, "failed", reason="The model conversion failed.")
        return self.job_view(await self.store.job(tenant, job.id))

    @staticmethod
    def job_view(row):
        return {"id": str(row["id"]), "product_id": row["product_id"], "status": row["status"],
                **({"info_points": row.get("info_points", [])} if row["status"] == "approved" else {}),
                "capture_provenance": row.get("capture_provenance") or (row.get("request") or {}).get("capture_provenance"),
                "report": row.get("report"), "reason": row.get("reason"), "progress": row.get('progress', [])}

    async def poll(self, tenant, job_id):
        await self.require(tenant)
        row = await self.store.job(tenant, job_id)
        if not row:
            fail("No such model job.", 404)
        if row["status"] not in {"queued", "running"}:
            return self.job_view(row)
        job = Job.model_validate(row["request"])
        if job.capture_provenance and getattr(self, "capture_evidence_kind", None) != job.capture_provenance.evidence_kind:
            # Ordinary dashboards remain readable without dispatching this job
            # to a different (possibly paid) forge. Only its consumer advances it.
            return self.job_view(row)
        result = await self.forge.poll(job)
        if result.id != job.id or result.tenant_id != job.tenant_id:
            fail("The model service returned the wrong job.", 502)
        if result.progress:
            await self.store.record_progress(tenant, job.id, [row.model_dump(mode='json') for row in result.progress])
        if result.status == "failed":
            await self.store.finish(tenant, job.id, "failed", reason="The model conversion failed.")
        elif result.status == "draft":
            if not result.report:
                fail("The model service returned no check report.", 502)
            reason = result.report.rejection(job)
            if reason is None:
                data = await self.forge.artifact(job)
                reason = check_artifact(data, result.report)
            if reason:
                await self.store.finish(tenant, job.id, "failed", result.report.model_dump(mode="json"), reason)
            else:
                await self.assets.put(tenant, job.id, data)
                await self._keep_studio(tenant, job, result.report)
                # Price is a real catalogue read after the geometry checks, not
                # a synthetic client timer or an inferred approval milestone.
                await self.catalogue.product(tenant, job.product_id)
                at = datetime.now(timezone.utc)
                costs = result.progress[-1].cost.model_dump(mode='json') if result.progress else (
                    row['progress'][-1]['cost'] if row.get('progress') else
                    {'amount_usd': None, 'basis': 'unknown', 'receipt_ids': []})
                await self.store.record_progress(tenant, job.id, [{'id': 'catalogue-price', 'stage': 'price',
                    'at': at.isoformat(), 'elapsed_ms': max(0, int((at-row['created_at']).total_seconds()*1000)),
                    'outcome': 'delivered', 'cost': costs}])
                await self.store.finish(tenant, job.id, "draft", result.report.model_dump(mode="json"))
        return self.job_view(await self.store.job(tenant, job.id))

    async def _keep_studio(self, tenant, job, report):
        """Copy the forge's studio media next to the model. Media are optional:
        a missing file is dropped from the report, never a reason to fail."""
        fetch = getattr(self.forge, "studio", None)
        kept = []
        for name in report.studio if fetch else []:
            try:
                await self.assets.put_media(tenant, job.id, name, await fetch(job, name))
                kept.append(name)
            except Exception:
                continue
        report.studio = kept

    async def studio(self, tenant, job_id, name):
        """Packshots and turntable video for a reviewed or draft model (admins only)."""
        await self.require(tenant)
        row = await self.store.job(tenant, job_id)
        if not row or row["status"] not in {"draft", "approved"} or name not in (row["report"] or {}).get("studio", []):
            fail("No studio file is available.", 404)
        data = await self.assets.get_media(tenant, job_id, name)
        return data, STUDIO_TYPES["." + name.rsplit(".", 1)[-1]]

    async def set_finishes(self, tenant, body: Finishes):
        await self.require(tenant)
        await self.catalogue.product(tenant, body.product_id)
        await self.store.set_finishes(tenant, body.product_id, [f.model_dump() for f in body.finishes])
        return {"saved": True, "product_id": body.product_id, "finishes": len(body.finishes)}

    async def finishes(self, tenant, product_id):
        await self.require(tenant)
        return {"product_id": product_id, "finishes": await self.store.finishes(tenant, product_id)}

    async def approve(self, tenant, job_id, review: Review, reviewer, model_sha256=None):
        await self.require(tenant)
        row = await self.store.job(tenant, job_id)
        if not row or row["status"] != "draft":
            fail("Only a checked draft can be approved.", 409)
        if (row["request"].get("capture_provenance") and not model_sha256) or (model_sha256 and model_sha256 != row["report"]["sha256"]):
            fail("Review this exact model version before approving.", 409)
        report = Report.model_validate(row["report"])
        reason = report.rejection(Job.model_validate(row["request"]))
        reason = reason or check_artifact(await self.assets.get(tenant, job_id), report)
        if reason:
            fail(reason, 409)
        if not await self.store.approve(tenant, job_id, review.model_dump(), reviewer):
            fail("This model has already been reviewed.", 409)
        await self._publish(tenant, {"id": job_id, "report": row["report"]})
        return {"approved": True, "id": str(job_id)}

    async def _publish(self, tenant, row):
        """Copy one approved model to the cloud cache prefix. Never blocks a view:
        a failed copy leaves that model on Rig's own route and is retried next time."""
        if not self.model_base:
            return False
        digest = row["report"]["sha256"]
        if digest in self.published:
            return True
        publish = getattr(self.assets, "publish", None)
        if publish is None:
            return False
        try:
            data = await self.assets.get(tenant, row["id"])
            if hashlib.sha256(data).hexdigest() != digest:
                return False
            await publish(digest, data)
        except (RigError, OSError, RuntimeError, ValueError):
            # Storage outage: the key-gated route still serves this model.
            log.warning("rig 3d: model %s was not published to the cloud cache", digest[:12])
            return False
        self.published.add(digest)
        return True

    async def mount_points(self, tenant, part, centre, centre_anchor, part_anchor):
        await self.require(tenant)
        c, p = await self.store.approved(tenant, centre), await self.store.approved(tenant, part)
        if not c or not p or centre_anchor not in c["report"]["anchors"] or part_anchor not in p["report"]["anchors"]:
            fail("Choose attachment points from approved models.")
        bundle = await self.catalogue._bundle(tenant, centre)
        product = next((p for p in bundle["products"] if (p.get("sku") or p.get("id")) == centre), {})
        if not await self.store.set_mounts(tenant, part, centre, product.get("family", ""), centre_anchor, part_anchor):
            fail("This part has no approved fit to that product.", 409)
        return {"saved": True}

    async def assembly(self, tenant, request: Assembly):
        await self.require(tenant)
        # Rebuild from current fits (do not trust the answers cache after revocation).
        from rigbox.logic import setups as build_setups
        bundle = await self.catalogue._bundle(tenant, request.product_id)
        products = [p for p in bundle["products"] if p.get("active", True)]
        centre = next((p for p in products if (p.get("sku") or p.get("id")) == request.product_id), None)
        if not centre:
            fail("No such product.", 404)
        from rigbox.best_value import add_chain, best_value, chain_options, keep_chain
        bundle_setups = best_value(build_setups(bundle), bundle, request.product_id)["setups"]
        setup = next((s for s in bundle_setups if s["tier"] == request.tier), None)
        if setup is None:
            fail("Choose a setup returned by this shop.")
        setup = copy.deepcopy(setup)
        fits = bundle["fits"]
        permitted = {p["sku"]: p for p, _ in fitting_parts(centre, products, fits)}
        roles = {p["role"]: p for p in setup["parts"][1:]}
        if not set(request.choices) <= roles.keys():
            fail("That setup has no such part.")
        # Parts on the centre product first; then the chain is rebuilt on what was
        # chosen, so a sight never stays on rings that are no longer in the build.
        for role, sku in request.choices.items():
            if roles[role].get("mounts_on"):
                continue
            part = permitted.get(sku)
            if not part or part["category"] != roles[role]["product"]["category"]:
                fail("That part has no approved fit.")
            roles[role]["product"] = {**public_product(part)}
        setup["parts"] = [p for p in setup["parts"] if not p.get("mounts_on")]
        tier_roles = {str(t.get("tier") or "complete"): t.get("roles") for t in _tiers(centre, bundle.get("templates"))}
        add_chain(setup, centre, products, fits, tier_roles.get(str(setup.get("tier") or "complete")))
        chained = {p["role"]: p for p in setup["parts"] if p.get("mounts_on")}
        for role, sku in request.choices.items():
            if not roles[role].get("mounts_on"):
                continue
            if role not in chained:
                fail("That part has no approved fit.")
            choices = {o["id"]: o for o in chain_options(setup, role, products, fits) or []}
            if sku != chained[role]["product"]["id"] and sku not in choices:
                fail("That part has no approved fit.")
            if sku in choices:
                chained[role]["product"] = choices[sku]
        setup = keep_chain(reprice(setup, products), setup)
        model = await self.store.approved(tenant, request.product_id)
        base = {"sample": self.sample, "setup": setup, "total": setup["total"],
                "product_id": request.product_id, "photo": photo_url(centre.get("image_url") or ""),
                "valid_until": int(time.time()) + 300, "options": {}}
        if not model:
            return {**base, "available": False, "models": [], "finishes": []}
        models = [await self._public(tenant, model, "centre", None)]
        base["finishes"] = await self.store.finishes(tenant, request.product_id)
        by_sku = {(p.get("sku") or p.get("id")): p for p in products}
        placed = {request.product_id: ("centre", centre, model)}
        for part in setup["parts"][1:]:
            sku, role = part["product"]["id"], part["role"]
            parent_role, parent, parent_model = placed.get(part.get("mounts_on") or request.product_id, (None, None, None))
            asset = await self.store.approved(tenant, sku)
            mount = await self._mount(tenant, sku, parent, parent_model, asset) if parent else None
            # A missing/unreviewed part model uses photos for the whole setup;
            # never silently display a misleading incomplete assembly.
            if not mount:
                return {**base, "available": False, "models": []}
            if parent_role != "centre":
                mount["on"] = parent_role
            models.append(await self._public(tenant, asset, role, mount))
            placed[sku] = (role, by_sku.get(sku, {"sku": sku}), asset)
            if part.get("mounts_on"):
                candidates = {o["id"]: o for o in chain_options(setup, role, products, fits) or []}
            else:
                candidates = {other: {"id": other, "name": row["name"]} for other, row in permitted.items()
                              if row["category"] == part["product"]["category"]}
            options = []
            for other, row in candidates.items():
                other_asset = await self.store.approved(tenant, other)
                if await self._mount(tenant, other, parent, parent_model, other_asset):
                    options.append({"id": other, "name": row["name"]})
            base["options"][role] = options
        if len(models) == 1:
            models[0]["info_points"] = model["info_points"]
        return {**base, "available": True, "models": models}

    async def _mount(self, tenant, sku, centre, model, asset):
        if not asset:
            return None
        rows = await self.store.mounts(tenant, sku, centre["sku"], centre.get("family", ""))
        for row in rows:
            rule = row["rule"] if not isinstance(row["rule"], str) else json.loads(row["rule"])
            if not rule_matches(rule, centre.get("attributes", {})):
                continue
            mapping = row["mount_points"]
            parent, child = mapping.get("centre"), mapping.get("part")
            if parent in model["report"]["anchors"] and child in asset["report"]["anchors"]:
                return {"parent": parent, "child": child,
                        "parent_anchor": model["report"]["anchors"][parent],
                        "part_anchor": asset["report"]["anchors"][child]}
        return None

    async def _public(self, tenant, row, role, mount):
        model = self.public_model(row, role, mount)
        if await self._publish(tenant, row):
            # Served from Cloudflare's edge and the browser cache: the base product is
            # downloaded once, and a swap only fetches the part that changed.
            model["url"] = f"{self.model_base}/{model['sha256']}.glb"
        return model

    @staticmethod
    def public_model(row, role, mount):
        # No raw report, storage path, receipt, source file or price input.
        return {"id": str(row["id"]), "product_id": row["product_id"], "role": role,
                "url": f"/v1/rig/3d/assets/{row['id']}", "mount": mount,
                "sha256": row["report"]["sha256"], "size_bytes": row["report"]["size_bytes"]}

    async def asset(self, tenant, job_id, *, preview=False):
        await self.require(tenant)
        row = await self.store.job(tenant, job_id)
        if not row or row["status"] not in ({"draft", "approved"} if preview else {"approved"}):
            fail("No approved model is available.", 404)
        data = await self.assets.get(tenant, job_id)
        if check_artifact(data, Report.model_validate(row["report"])):
            fail("The saved model failed its integrity check.", 503)
        return data


def check_artifact(data: bytes, report: Report):
    if len(data) != report.size_bytes or hashlib.sha256(data).hexdigest() != report.sha256:
        return "The model does not match its check report"
    try:
        magic, version, length, size, chunk = struct.unpack_from("<4sIIII", data)
        if magic != b"glTF" or version != 2 or length != len(data) or chunk != 0x4E4F534A:
            raise ValueError("GLB header")
        doc = json.loads(data[20:20 + size])
        if "EXT_meshopt_compression" not in doc.get("extensionsUsed", []):
            return "The model has no supported mesh compression"
        # Self-contained GLBs only. A loader must never fetch arbitrary textures,
        # credentials or remote buffer URLs embedded in an uploaded model.
        if any("uri" in obj for group in ("buffers", "images") for obj in doc.get(group, [])):
            return "The model contains an external resource"
        nodes = doc.get("nodes", [])
        roots = doc.get("scenes", [])[doc.get("scene", 0)].get("nodes", [])
        names = {n.get("name"): n for i, n in enumerate(nodes) if i in roots}
        if len([n for n in nodes if n.get("name") in report.anchors]) != len(report.anchors):
            return "The named anchors are ambiguous"
        for name, anchor in report.anchors.items():
            node = names.get(name)
            if not node or "matrix" in node or node.get("scale", [1, 1, 1]) != [1, 1, 1]:
                return "The named anchors do not match the GLB"
            if any(abs(a / 1000 - b) > 1e-6 for a, b in zip(anchor.position_mm, node.get("translation", [0, 0, 0]))):
                return "The named anchors do not match the GLB"
            if any(abs(a - b) > 1e-6 for a, b in zip(anchor.quaternion, node.get("rotation", [0, 0, 0, 1]))):
                return "The named anchors do not match the GLB"
    except (ValueError, KeyError, IndexError, AttributeError, TypeError, struct.error):
        return "The GLB is not valid"
    return None


def photo_url(value):
    """No credentials, signed queries or script URLs in the photo fallback."""
    try:
        parsed = urlsplit(value)
        if (parsed.username or parsed.password or parsed.query or parsed.fragment
                or (parsed.scheme and parsed.scheme != "https") or value.startswith("//")):
            return ""
        return value if (parsed.scheme == "https" and parsed.hostname) or value.startswith("/") else ""
    except ValueError:
        return ""
