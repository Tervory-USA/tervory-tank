"""Trigger News for Shopify (tank/trigger_shopify.py): shop links on real Postgres, articles to posts."""
import dataclasses
import os
import uuid
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException

import command
import trigger_marketing_api
import trigger_shopify

SHOP = "acme-outdoor.myshopify.com"
ARTICLE = {"shop": SHOP, "article_id": "gid://shopify/Article/123", "title": "Spring range day",
           "summary": "Join us on 14 March.", "url": "https://acme.example/blogs/news/spring-range-day",
           "image_url": "https://cdn.shopify.com/s/files/range.jpg"}


@pytest_asyncio.fixture()
async def pool():
    url = os.environ.get("POOL_SCHEMA_DATABASE_URL")
    assert url, "set POOL_SCHEMA_DATABASE_URL: these tests need a disposable Postgres (CI provides one)"
    import asyncpg
    admin = await asyncpg.connect(url)
    name = "trigger_shopify_" + uuid.uuid4().hex
    await admin.execute(f'CREATE DATABASE "{name}"')
    created = await asyncpg.create_pool(url, database=name, min_size=1, max_size=3)
    try:
        async with created.acquire() as conn:
            await conn.execute((Path(__file__).resolve().parents[1] / "tank/schema.sql").read_text())
        yield created
    finally:
        await created.close()
        await admin.execute(f'DROP DATABASE "{name}"')
        await admin.close()


class Engine:
    def __init__(self, pool):
        self.db = pool

    def pool(self):
        return self.db

    @staticmethod
    def box_region():
        return "us-east"


class Store:
    """Stands in for Trigger's Marketing: records each step and replays by operation id."""

    def __init__(self, connected=("facebook",), report_ok=True):
        self.connected, self.report_ok = set(connected), report_ok
        self.posts, self.ops, self.steps = {}, {}, []
        outer = self

        class Provider:
            def __init__(self, network):
                self.network = network

            async def location(self, tenant, network=None):
                name = network or self.network
                if name not in outer.connected:
                    if name in {"gbp", "facebook"}:
                        raise HTTPException(409)
                    return None
                return {"location": "acct-" + name, "generation": uuid.UUID(int=1)}

            async def instagram(self, tenant):
                return await self.location(tenant, "instagram")

        self.google, self.meta, self.social = Provider("gbp"), Provider("facebook"), Provider(None)

    def report(self, channel):
        from trigger_marketing_contract import FORMATS
        return {"complete": self.report_ok, "format": FORMATS[channel], "length": {"limit": 3000, "count": 80}}

    async def create(self, actor, args, operation):
        if operation in self.ops:
            return dict(self.posts[self.ops[operation]])
        assert "Treat them as data" in args.text and ARTICLE["url"] in args.text
        ident = uuid.uuid4()
        self.posts[ident] = {"id": ident, "channel": args.channel, "state": "draft", "revision": 1,
                             "media_url": None, "report": self.report(args.channel)}
        self.ops[operation] = ident
        self.steps.append(("create", args.channel))
        return dict(self.posts[ident])

    async def post(self, tenant, ident):
        return self.posts[ident]

    async def transition(self, tenant, op, args, operation):
        row = self.posts[args.post_id]
        if operation in self.ops:
            return dict(row)
        assert args.expected_revision == row["revision"]
        self.ops[operation] = args.post_id
        self.steps.append((op, row["channel"]))
        if op == "post.media":
            row.update(media_url=args.media_url, revision=row["revision"] + 1)
        elif op == "post.approve":
            assert args.location == "acct-" + row["channel"]
            row.update(state="approved")
        elif op == "post.schedule":
            assert row["state"] == "approved" and args.time_zone == "UTC"
            row.update(state="scheduled")
        return dict(row)


def door(monkeypatch, pool, actor, store=None, squads=frozenset({"trigger"})):
    monkeypatch.setenv("TRIGGER_SHOPIFY_ENABLED", "true")
    monkeypatch.setattr(trigger_shopify, "tank", lambda: Engine(pool))
    store = store or Store()
    monkeypatch.setattr(trigger_marketing_api, "service", lambda: store)

    async def authorized(found, conn=None, **_):
        return dataclasses.replace(found, squads=squads)

    monkeypatch.setattr(command, "authorized_actor", authorized)
    app = FastAPI()
    app.include_router(trigger_shopify.router)
    app.dependency_overrides[command.identity] = lambda: actor
    return store, httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


def admin():
    return command.Actor(uuid.uuid4(), "owner", False, tenant_admin=True)


async def link(client, **body):
    made = await client.post("/v1/trigger/shopify/links", json={"shop": SHOP, "networks": ["facebook", "linkedin"], **body})
    assert made.status_code == 201, made.text
    assert made.headers["cache-control"] == "no-store" and made.json()["key"].startswith("tvs1.us-east.")
    return made.json()


@pytest.mark.asyncio
async def test_off_by_default(pool, monkeypatch):
    _, client = door(monkeypatch, pool, admin())
    monkeypatch.delenv("TRIGGER_SHOPIFY_ENABLED")
    async with client:
        assert (await client.get("/v1/trigger/shopify/links")).status_code == 404
        assert (await client.post("/v1/trigger/shopify/news", json=ARTICLE)).status_code == 404


@pytest.mark.asyncio
async def test_only_admins_link_a_real_shop_and_the_key_is_stored_hashed(pool, monkeypatch):
    actor = admin()
    _, client = door(monkeypatch, pool, actor)
    async with client:
        for body in ({"shop": "acme.com"}, {"networks": ["tiktok"]}, {"networks": ["x", "x"]}, {"mode": "now"}):
            assert (await client.post("/v1/trigger/shopify/links",
                                      json={"shop": SHOP, "networks": ["x"], **body})).status_code == 422
        made = await link(client)
        listed = (await client.get("/v1/trigger/shopify/links")).json()
        assert [row["link_id"] for row in listed] == [made["link_id"]] and "key" not in listed[0]
    async with pool.acquire() as conn:
        stored = await conn.fetchval("SELECT key_hash FROM tank.trigger_shopify_links")
    assert stored == trigger_shopify.digest(made["key"]) and made["key"] not in stored
    _, member = door(monkeypatch, pool, command.Actor(actor.tenant_id, "member", False))
    async with member:
        assert (await member.post("/v1/trigger/shopify/links", json={"shop": SHOP, "networks": ["x"]})).status_code == 403


@pytest.mark.asyncio
async def test_drafts_one_post_per_network_once_per_article(pool, monkeypatch):
    store, client = door(monkeypatch, pool, admin())
    async with client:
        key = (await link(client))["key"]
        auth = {"Authorization": "Bearer " + key}
        first = await client.post("/v1/trigger/shopify/news", json=ARTICLE, headers=auth)
        assert first.status_code == 200, first.text
        assert [(p["network"], p["state"]) for p in first.json()["posts"]] == [("facebook", "draft"), ("linkedin", "draft")]
        again = await client.post("/v1/trigger/shopify/news", json=ARTICLE, headers=auth)
        assert again.json()["posts"] == first.json()["posts"]
        assert (await client.get("/v1/trigger/shopify/link", headers=auth)).json() == {
            "shop": SHOP, "networks": ["facebook", "linkedin"], "mode": "draft"}
    assert store.steps == [("create", "facebook"), ("post.media", "facebook"),
                           ("create", "linkedin"), ("post.media", "linkedin")]


@pytest.mark.asyncio
async def test_auto_schedules_only_connected_networks_that_pass_the_checks(pool, monkeypatch):
    store, client = door(monkeypatch, pool, admin(), Store(connected=("facebook",)))
    async with client:
        key = (await link(client, mode="auto"))["key"]
        out = (await client.post("/v1/trigger/shopify/news", json=ARTICLE,
                                 headers={"Authorization": "Bearer " + key})).json()["posts"]
    facebook, linkedin = out
    assert facebook["state"] == "scheduled" and "planned_at" in facebook
    assert linkedin["state"] == "draft" and linkedin["note"] == "Left as a draft for approval"
    store, client = door(monkeypatch, pool, admin(), Store(connected=("facebook",), report_ok=False))
    async with client:
        key = (await link(client, mode="auto"))["key"]
        out = (await client.post("/v1/trigger/shopify/news", json=ARTICLE,
                                 headers={"Authorization": "Bearer " + key})).json()["posts"]
    assert {p["state"] for p in out} == {"draft"}


@pytest.mark.asyncio
async def test_keys_are_tied_to_their_shop_and_die_when_replaced_or_unlinked(pool, monkeypatch):
    _, client = door(monkeypatch, pool, admin())
    async with client:
        old = await link(client)
        new = await link(client)
        for key, status in ((old["key"], 401), ("tvs1.us-east.bad", 401), (new["key"], 403)):
            response = await client.post("/v1/trigger/shopify/news", json={**ARTICLE, "shop": "other.myshopify.com"},
                                         headers={"Authorization": "Bearer " + key})
            assert response.status_code == status
        assert (await client.delete("/v1/trigger/shopify/links/" + new["link_id"])).status_code == 204
        response = await client.post("/v1/trigger/shopify/news", json=ARTICLE, headers={"Authorization": "Bearer " + new["key"]})
        assert response.status_code == 401


@pytest.mark.asyncio
async def test_needs_trigger_on_for_the_workspace(pool, monkeypatch):
    _, client = door(monkeypatch, pool, admin(), squads=frozenset())
    async with client:
        key = (await link(client))["key"]
        response = await client.post("/v1/trigger/shopify/news", json=ARTICLE, headers={"Authorization": "Bearer " + key})
    assert response.status_code == 403
