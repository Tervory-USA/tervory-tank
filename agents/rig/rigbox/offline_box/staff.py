"""Staff view of the store box (approved Figma page "15 · Proposed states", 24 Nov).

Read only. Every state comes from this box's own journal and its last sync run:
a saved cart line, a saved or sent store-cart hand-off, an item the cloud could
not confirm, and the box being offline. No contact details are ever shown, and
nothing here sends, retries or changes an item.
"""
from __future__ import annotations

import html
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse

from . import settings

ASSETS = Path(__file__).resolve().parent / "staff"
ICON_FILES = {
    icon: f"{icon}.svg"
    for icon in (
        "hard-drive", "shopping-bag", "wifi-off", "clock-3", "send", "check",
        "circle-check", "lock-keyhole", "list", "circle-help", "triangle-alert", "stand-in",
    )
}
# Back orders, quantity changes, removals and stock checks need the store's live system.
CONNECTION_ACTIONS = ("Back order", "Change quantity", "Remove", "Check stock")


def _money(amount: Any, currency: Any) -> str:
    try:
        value = Decimal(str(amount))
    except (InvalidOperation, ValueError):
        return ""
    symbol = {"USD": "$", "ZAR": "R", "EUR": "€", "GBP": "£"}.get(str(currency or "USD"))
    text = f"{value:,.2f}"
    return f"{symbol}{text}" if symbol else f"{text} {currency}"


def _delivery(delivery: Any) -> str:
    """The existing Rig product card's delivery line (widget `d()`), unchanged."""
    d = delivery if isinstance(delivery, dict) else {}
    number = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
    if number(d.get("min_days")) and number(d.get("max_days")):
        return f"Delivery: {d['min_days']}–{d['max_days']} business days"
    if number(d.get("ship_days")):
        return f"Delivery: {d['ship_days']} business days"
    return f"Delivery: {d['eta']}" if isinstance(d.get("eta"), str) and d["eta"] else ""


def _time(value: Any) -> str:
    try:
        return datetime.fromisoformat(str(value)).astimezone().strftime("%H:%M")
    except ValueError:
        return ""


async def staff_state(journal: Any, products: dict[str, str], online: bool) -> dict[str, Any]:
    """The box's states for one store, newest stream first. Pure data; no sends."""
    rows = await journal.stream_all()
    streams: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        streams.setdefault(row["stream"], []).append(row)
    waiting = [row for row in rows if row["status"] == "queued" and row["reason"] != "uncertain"]

    def product(row: dict[str, Any]) -> tuple[str, str]:
        body = row["body"]
        if row["kind"] == "cart_add":
            line = body.get("line") or {}
            return str(line.get("product_id", "")), str(line.get("title", ""))
        payload = body.get("payload") or {}
        sku = str((payload.get("product") or {}).get("id", "")) if isinstance(payload, dict) else ""
        return sku, products.get(sku, "")

    def lines(stream: list[dict[str, Any]]) -> list[tuple[str, str]]:
        return [product(row) for row in stream if row["kind"] == "cart_add"]

    cards: list[dict[str, Any]] = []
    for stream in sorted(streams.values(), key=lambda items: -items[-1]["seq"]):
        handoff = next((row for row in stream if row["kind"] == "cart_handoff"), None)
        for row in reversed(stream):
            if row["status"] == "queued" and row["reason"] == "uncertain":
                cards.append({"state": "uncertain", "items": lines(stream) if row["kind"] == "cart_handoff" else [product(row)]})
        if handoff is not None and handoff["status"] == "synced":
            cards.append({"state": "sent", "items": lines(stream), "time": _time(handoff["synced_at"])})
        elif handoff is not None and handoff["reason"] in (None, "offline"):
            cards.append({"state": "handoff", "items": lines(stream)})
        elif handoff is None:
            for row in reversed(stream):
                if row["kind"] == "cart_add" and row["status"] == "queued" and row["reason"] in (None, "offline"):
                    line = row["body"].get("line") or {}
                    cards.append({"state": "saved", "line": {"title": str(line.get("title", "")), "sku": str(line.get("product_id", "")),
                                                             "price": _money(line.get("price"), line.get("currency")),
                                                             "delivery": _delivery(line.get("delivery"))}})
    return {"online": online, "waiting": len(waiting), "waiting_titles": [product(row)[1] for row in waiting], "cards": cards}


def _icon(name: str, size: int = 24) -> str:
    return f'<img src="/staff/assets/{name}.svg" width="{size}" height="{size}" alt="">'


def _head(icon: str, title: str, text: str, success: bool = False) -> str:
    badge = f'<div class="sb-badge{" sb-ok" if success else ""}">{_icon(icon)}</div>'
    return f'<div class="sb-head">{badge}<div><h3>{title}</h3><p>{text}</p></div></div>'


def _pair(icon: str, sku: str, title: str) -> str:
    return f'<div class="sb-pair">{_icon(icon)}<div><p>{html.escape(sku)}</p><p>{html.escape(title)}</p></div></div>'


def _card(card: dict[str, Any]) -> str:
    e = html.escape
    if card["state"] == "saved":
        line = card["line"]
        delivery = f'<p class="sb-delivery">{e(line["delivery"])}</p>' if line["delivery"] else ""
        body = (f'<div class="sb-line">{_icon("shopping-bag")}<div class="sb-product"><p class="sb-title">{e(line["title"])}</p>'
                f'<p class="sb-sku">{e(line["sku"])}</p><p class="sb-price">{e(line["price"])}</p>{delivery}</div></div>'
                '<p class="sb-foot">Saved</p>')
        return f'<section class="sb-card" data-state="saved">{_head("hard-drive", "Saved on this box", "It&#39;s added to the store&#39;s cart when the box is back online.")}{body}</section>'
    if card["state"] == "handoff":
        pairs = "".join(_pair("send", sku, title) for sku, title in card["items"])
        return (f'<section class="sb-card" data-state="handoff">{_head("clock-3", "Ready to send to the store", "Saved on this box. It goes to the store as soon as the box is back online.")}'
                f'<div class="sb-body">{pairs}<div class="sb-status"><div class="sb-badge">{_icon("hard-drive")}</div><p>Waiting to send</p></div></div></section>')
    if card["state"] == "sent":
        pairs = "".join(_pair("send", sku, title) for sku, title in card["items"])
        return (f'<section class="sb-card sb-short" data-state="sent">{_head("circle-check", "Sent to the store", "The store has it and takes it from here.", True)}'
                f'<div class="sb-body">{pairs}<div class="sb-status"><div class="sb-badge sb-ok">{_icon("check")}</div><p>Sent {e(card["time"])}</p></div></div></section>')
    pairs = "".join(_pair("circle-help", sku, title) for sku, title in card["items"])
    return (f'<section class="sb-card" data-state="uncertain">{_head("triangle-alert", "Check this item", "We couldn&#39;t confirm it reached the store, so it won&#39;t be sent again automatically.")}'
            f'<div class="sb-body">{pairs}<div class="sb-status"><div class="sb-badge">{_icon("circle-help")}</div><p>Needs staff to check</p></div></div></section>')


CSS = """
.sb{--sb-text:#001840;--sb-muted:#3d4a66;--sb-border:#b8bfd0;--sb-canvas:#f4f6fa;min-height:100vh;box-sizing:border-box;background:var(--sb-canvas);color:var(--sb-text);font-family:Inter,Arial,sans-serif;line-height:normal;padding-bottom:40px}
.sb *{box-sizing:border-box;margin:0}
.sb-top{height:68px;background:#fff;border-bottom:1px solid var(--sb-border);padding:18px 40px 0}
.sb-top h1{font-size:24px;font-weight:600}
.sb-main{padding:24px 48px 0}
.sb-rule{width:28px;height:2px;background:var(--sb-text)}
.sb-widget{margin-top:10px;height:40px;border-bottom:1px solid var(--sb-border)}
.sb-widget h2{font-size:20px;font-weight:600}
.sb-grid{margin-top:36px;display:grid;grid-template-columns:840px 480px;column-gap:24px;align-items:start;justify-content:space-between}
.sb-left,.sb-right{display:flex;flex-direction:column;gap:16px;min-width:0}
.sb-visual{height:394px;background:#fff;border:1px solid #d5d0c3;border-radius:12px;display:flex;align-items:center;justify-content:center;overflow:hidden}
.sb-visual img{width:600px;height:300px;display:block}
.sb-indicator{display:flex;align-items:center;gap:16px;height:64px;padding:0 39px 0 15px;background:#fff;border:1px solid var(--sb-border);border-radius:12px}
.sb-indicator div{flex:1 0 0;display:flex;flex-direction:column;gap:7px;font-size:16px}
.sb-indicator strong{font-weight:600}
.sb-card{background:#fff;border:1px solid var(--sb-border);border-radius:12px;overflow:hidden}
.sb-head{display:flex;gap:16px;padding:14px 16px 16px 14px;min-height:100px;border-bottom:1px solid var(--sb-border)}
.sb-short .sb-head{min-height:84px}
.sb-head h3{font-size:20px;font-weight:600;margin-bottom:8px}
.sb-head p{font-size:16px}
.sb-badge{flex:none;width:48px;height:48px;border-radius:12px;background:var(--sb-canvas);display:flex;align-items:center;justify-content:center}
.sb-badge.sb-ok{background:#fff;border:2px solid #1e7a46}
.sb-body{padding:18px 16px 20px 14px}
.sb-pair{display:flex;gap:20px;padding:0 8px 0 4px}
.sb-pair img{margin-top:6px;flex:none}
.sb-pair div{display:flex;flex-direction:column;gap:15px;font-size:16px}
.sb-pair+.sb-pair{margin-top:16px}
.sb-status{display:flex;align-items:center;gap:16px;margin-top:20px;padding-top:20px;border-top:1px solid var(--sb-border);font-size:16px}
.sb-line{display:flex;gap:20px;padding:22px 16px 0 18px}
.sb-line>img{margin-top:7px;flex:none}
.sb-product{flex:1 0 0;min-width:0;display:flex;flex-direction:column;gap:8px;padding:8px 18px;border:1px solid #d5d8de;border-radius:10px;min-height:152px;color:#1c1e21}
.sb-title{font-size:17px;font-weight:600;line-height:39px}
.sb-sku{font-size:16px;line-height:18px;color:#5c6370}
.sb-price{font-size:17px;font-weight:600;line-height:42px}
.sb-delivery{font-size:16px;line-height:20px}
.sb-foot{font-size:16px;padding:16px 16px 16px 14px}
.sb-count{display:flex;gap:20px;padding:22px 16px 0 18px}
.sb-count>img{margin-top:6px;flex:none}
.sb-count div{display:flex;flex-direction:column;gap:15px;font-size:16px}
.sb-count strong{font-weight:600}
.sb-waiting{margin:28px 16px 0 14px;border-top:1px solid var(--sb-border);padding:22px 0 26px 4px;display:flex;flex-direction:column;gap:12px}
.sb-waiting p{display:flex;gap:20px;align-items:center;font-size:16px}
.sb-actions{display:flex;flex-direction:column;gap:8px;padding:17px 16px 16px 14px}
.sb-actions button{position:relative;height:48px;border:0;border-radius:8px;background:rgba(0,24,64,.38);color:#fff;font:400 13px/18px Inter,Arial,sans-serif;text-align:center;cursor:not-allowed}
.sb-actions button img{position:absolute;left:16px;top:15px}
@media (max-width:1399px){.sb-grid{grid-template-columns:minmax(0,840fr) minmax(0,480fr)}}
@media (max-width:760px){
.sb-top{padding:18px 16px 0}
.sb-main{padding:24px 16px 0}
.sb-grid{margin-top:18px;display:flex;flex-direction:column;align-items:stretch;gap:16px}
.sb-left,.sb-right{display:contents}
.sb-visual{order:1;height:208px}
.sb-visual img{width:327px;height:163.5px}
.sb-right>*{order:2}
.sb-indicator{order:3;padding-right:21px}
.sb-product{min-height:152px}
}
"""


def render(state: dict[str, Any]) -> str:
    offline = not state["online"]
    right = []
    if offline and state["waiting"]:
        titles = "".join(f'<p>{_icon("clock-3")}{html.escape(t)}</p>' for t in state["waiting_titles"])
        right.append(f'<section class="sb-card" data-state="offline">{_head("wifi-off", "This box is offline", "Everything is saved here and sends automatically when it&#39;s back online.")}'
                     f'<div class="sb-count">{_icon("list")}<div><strong>{state["waiting"]}</strong><p>waiting</p></div></div>'
                     f'<div class="sb-waiting">{titles}</div></section>')
    right += [_card(card) for card in state["cards"]]
    if offline:
        buttons = "".join(f'<button type="button" disabled>{_icon("lock-keyhole", 18)}{name}</button>' for name in CONNECTION_ACTIONS)
        right.append(f'<section class="sb-card sb-short" data-state="connection">{_head("lock-keyhole", "Needs a connection", "These can be done once the box is back online.")}'
                     f'<div class="sb-actions">{buttons}</div></section>')
    indicator = (f'<div class="sb-indicator" role="status">{_icon("wifi-off")}<div><strong>Offline</strong>'
                 f'<span>{state["waiting"]} waiting to send</span></div>{_icon("clock-3", 20)}</div>') if offline else ""
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>Store box</title><style>body{{margin:0}}{CSS}</style></head><body><div class="sb">'
            '<header class="sb-top"><h1>Rig</h1></header><main class="sb-main"><div class="sb-rule"></div>'
            '<div class="sb-widget"><h2>Store box</h2></div><div class="sb-grid">'
            f'<div class="sb-left"><div class="sb-visual">{_icon("stand-in", 600)}</div>{indicator}</div>'
            f'<div class="sb-right">{"".join(right)}</div></div></main></div></body></html>')


def mount(application: FastAPI) -> None:
    @application.get("/staff/assets/{name}.svg", include_in_schema=False)
    async def asset(name: str) -> FileResponse:
        filename = ICON_FILES.get(name)
        if filename is None:
            raise HTTPException(404)
        base = ASSETS.resolve()
        candidate = base / filename
        try:
            path = candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            raise HTTPException(404) from None
        if candidate.is_symlink() or path.parent != base or not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="image/svg+xml", headers={"Cache-Control": "no-store"})

    @application.get("/staff", include_in_schema=False)
    async def staff(store: str | None = None) -> HTMLResponse:
        box = getattr(application.state, "box", None)
        if box is None:
            raise HTTPException(503)
        journals = box["journals"]
        tenants = journals.tenants()
        try:
            tenant = settings.tenant(store) if store else (tenants[0] if len(tenants) == 1 else None)
            journal = journals(tenant) if tenant else None
        except (settings.SettingError, KeyError):
            journal = None
        if journal is None:
            raise HTTPException(404)
        names = {p["sku"]: str(p.get("name", "")) for p in await application.state.rig.store.products(tenant)}
        syncer = box.get("syncer")
        state = await staff_state(journal, names, bool(syncer and syncer.last.get("online")))
        return HTMLResponse(render(state), headers={"Cache-Control": "no-store"})
