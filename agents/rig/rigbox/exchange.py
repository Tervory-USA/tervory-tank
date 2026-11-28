"""Confirmed catalogue rows use the retailer importer and its tenant transaction."""
import hashlib
import json
from pathlib import Path
from copy import copy
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from .catalogue import families_from
from .retailer import Retailer, map_import
from .service import RigError


class Product(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku: str
    name: str
    brand: str
    category: str
    price: str
    currency: str
    image_url: str
    active: bool
    url: str = ""
    family: str = ""
    gtin: str = ""


class Mutation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    import_id: UUID
    row_number: int = Field(gt=0)
    record_id: str | None = None
    values: Product | None = None
    undo: bool = False


def feed(values):
    row = values.model_dump()
    row.update(upc=row.pop("gtin"), quantity=int(row.pop("active")))
    return {"provider":"exchange", "site":"exchange", "currency":row["currency"], "price_basis":"selling", "rows":[row]}


def conflict():
    return RigError("conflict", "The catalogue record changed.", 409)


async def page(store, tenant, after):
    async with store.pool.acquire() as conn:
        rows = await conn.fetch("""SELECT sku AS id,sku,name,brand,category,price::text,currency,image_url,active,url,family,gtin
            FROM agent_rig.products WHERE tenant_id=$1 AND ($2::text IS NULL OR sku>$2) ORDER BY sku LIMIT 200""", UUID(tenant), after)
        return {"records":[dict(row) for row in rows]}


async def snapshot(conn, tenant, sku):
    state = await conn.fetchval("""SELECT jsonb_build_object(
        'product',(SELECT to_jsonb(p) || jsonb_build_object('price',p.price::text) FROM agent_rig.products p WHERE tenant_id=$1 AND sku=$2),
        'private',(SELECT attributes FROM agent_rig.product_private_attributes WHERE tenant_id=$1 AND sku=$2),
        'cost',(SELECT to_jsonb(c) || jsonb_build_object('cost',c.cost::text) FROM agent_rig.supplier_costs c WHERE tenant_id=$1 AND sku=$2),
        'deleted', EXISTS(SELECT FROM agent_rig.deleted_products WHERE tenant_id=$1 AND sku=$2))""", tenant, sku)
    return json.loads(state)


async def restore(store, conn, tenant, sku, before, after):
    if await snapshot(conn, UUID(tenant), sku) != after:
        raise conflict()
    if before["product"]:
        await store.upsert_product(tenant, {**before["product"], "private_attributes":before["private"]})
        await conn.execute("UPDATE agent_rig.products SET updated_at=$3::text::timestamptz WHERE tenant_id=$1 AND sku=$2", UUID(tenant), sku, before["product"]["updated_at"])
    else:
        # Foreign keys with cascade must never delete another operation's rows.
        references = await conn.fetchval("""SELECT EXISTS(SELECT FROM agent_rig.tiger_receipts WHERE tenant_id=$1 AND sku=$2)
            OR EXISTS(SELECT FROM agent_rig.feed_products WHERE tenant_id=$1 AND sku=$2)
            OR EXISTS(SELECT FROM agent_rig.rig_3d_jobs WHERE tenant_id=$1 AND product_id=$2)
            OR EXISTS(SELECT FROM agent_rig.fits WHERE tenant_id=$1 AND (part_sku=$2 OR fits_sku=$2))""", UUID(tenant), sku)
        if references:
            raise conflict()
        await conn.execute("DELETE FROM agent_rig.products WHERE tenant_id=$1 AND sku=$2", UUID(tenant), sku)
    cost = before["cost"]
    await conn.execute("DELETE FROM agent_rig.supplier_costs WHERE tenant_id=$1 AND sku=$2", UUID(tenant), sku)
    if cost:
        await conn.execute("INSERT INTO agent_rig.supplier_costs SELECT * FROM jsonb_populate_record(NULL::agent_rig.supplier_costs,$1::jsonb)", json.dumps(cost))
    if before["deleted"]:
        await conn.execute("INSERT INTO agent_rig.deleted_products(tenant_id,sku) VALUES($1,$2) ON CONFLICT DO NOTHING", UUID(tenant), sku)
    families = families_from(await store.products(tenant))
    for family in {(state["product"] or {}).get("family") for state in (before, after)} - {None,""}:
        await store.set_family(tenant, family, families.get(family, []))


async def mutate(service, tenant, data):
    body = Mutation.model_validate(data)
    digest = hashlib.sha256(body.model_dump_json().encode()).hexdigest()
    key = UUID(tenant), body.import_id, body.row_number
    async with service.store.atomic(tenant) as store, store.pool.acquire() as conn:
        if not await conn.fetchval("SELECT to_regclass('agent_rig.catalogue_exchange') IS NOT NULL"):
            await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('agent_rig.catalogue_exchange',0))")
            await conn.execute(Path(__file__).with_name("exchange_policy.sql").read_text())
            if not await conn.fetchval("SELECT to_regclass('agent_rig.catalogue_exchange') IS NOT NULL"):
                raise RigError("unavailable", "Catalogue import requires tenant isolation.", 503)
        receipt = await conn.fetchrow("SELECT * FROM agent_rig.catalogue_exchange WHERE tenant_id=$1 AND import_id=$2 AND row_number=$3", *key)
        if body.undo:
            if not receipt or receipt["sku"] != body.record_id or body.values is not None:
                raise conflict()
            if not receipt["undone"]:
                await restore(store, conn, tenant, body.record_id, json.loads(receipt["before_value"]), json.loads(receipt["after_value"]))
                await conn.execute("UPDATE agent_rig.catalogue_exchange SET undone=true WHERE tenant_id=$1 AND import_id=$2 AND row_number=$3", *key)
            return {"id": body.record_id}
        if receipt:
            if receipt["digest"] != digest or receipt["undone"]:
                raise conflict()
            return {"id":receipt["sku"]}
        if not body.values:
            raise ValueError("Missing catalogue row")
        sku = body.values.sku
        before = await snapshot(conn, key[0], sku)
        if bool(before["product"]) != bool(body.record_id) or body.record_id not in (None, sku):
            raise conflict()
        envelope = feed(body.values)
        mapped, _ = map_import(envelope)
        if mapped["rejected"]:
            raise ValueError("Invalid product")
        scoped = copy(service)
        scoped.store = store
        result = await Retailer(scoped).import_file(tenant, envelope, suggest_fits=False)
        if not result["ok"]:
            raise ValueError(result["message"])
        await conn.execute("""INSERT INTO agent_rig.catalogue_exchange(tenant_id,import_id,row_number,sku,digest,before_value,after_value)
            VALUES($1,$2,$3,$4,$5,$6::jsonb,$7::jsonb)""", *key, sku, digest, json.dumps(before), json.dumps(await snapshot(conn,key[0],sku)))
        return {"id":sku}
