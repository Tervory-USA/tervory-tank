#!/usr/bin/env python3
"""Set up the demo store on Server A through Tank's own admin routes (14 Dec 2026).

The founder wants Rig and Zin.Zan running on real websites now. The demo store tenant was
made through app.tervory.com's own sign-up form; this script acts as that store's signed-in
admin and calls the same Tank routes the Workspace Rig screens call. Nothing is written to a
database directly and no test fixture is seeded: the catalogue goes in through the feed
mapping, confirm and import steps, exactly as a retailer's file would.

  store_demo_setup.py check   the demo store's Rig panel: products, fits, receipts
  store_demo_setup.py rig     store settings, price rule, the Archon demo catalogue
                              (ops/store-demo/custom-nation-archon.json), fit approvals,
                              and an embed key for https://customnation.co.za
  store_demo_setup.py zinzan-film FILM.mp4
                              Zin.Zan store install (quote platform, Custom Nation), the Archon
                              products, and the film upload; prints the video id and a small
                              contact sheet of frames (base64 JPEG) so dots can be placed
  store_demo_setup.py zinzan-dots VIDEO MOMENTS_JSON
                              the reviewed dots for that video, published
  store_demo_setup.py tngo-link SEAL_TO_PEM_BASE64
                              links TNGO's Archon channel to the demo store the way TNGO's Brand
                              Studio does: the store admin's link code (Zin.Zan admin), then TNGO's
                              bind call to Tank with ZINZAN_TNGO_SERVICE_TOKEN (derived from the
                              sign-in master key, as the release does). Prints that token only
                              RSA-OAEP sealed to the given public key, for TNGO's Worker setting.
  store_demo_setup.py zinzan-tngo TNGO_FILM_ID
                              Zin.Zan reads the film from TNGO (source tngo) for the demo store

The Zin.Zan store keys are derived from TANK_KEY_RIG and the tenant, so every run uses the
same pair and the edge keeps accepting the admin key it already holds.

The printed embed key is a publishable shop key (it ships in page HTML), not a secret.
No setting value is printed.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

TANK = "https://tank-api.tervory.com"
# The demo store, signed up through app.tervory.com/sign-up (accounts@tervory.com).
TENANT = "72b15c9a-1a0c-4323-9e8c-8c4cb6781e17"
ADMIN = "f116c31e-0831-4ac1-9e92-20d9a9fb50c0"
SITE = "https://customnation.co.za"
CATALOGUE = Path(__file__).resolve().parent / "store-demo" / "custom-nation-archon.json"
ZINZAN = "https://zinzan.tervory.com"
ZINZAN_ORIGINS = ["https://customnation.co.za", "https://tngo.tv"]
QUOTE_URL = "https://customnation.co.za/contact"
TANK_PUBLIC = "https://tank.tervory.com"
TNGO_CHANNEL = {"channel_id": "channel_manufacturer_c0628219d1c60484", "channel_slug": "archon-firearms"}
AGENT = "Mozilla/5.0 (X11; Linux x86_64) TervoryOps/1.0 (+https://tervory.com)"


def settings() -> dict[str, str]:
    values: dict[str, str] = {}
    for blob in (os.environ.get("SERVER_SETTINGS_EXTRA", ""), os.environ.get("SERVER_SETTINGS", "")):
        for line in blob.splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                name, _, value = line.partition("=")
                if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name.strip()) and value.strip():
                    values[name.strip()] = value.strip()
    if os.environ.get("GITHUB_ACTIONS") == "true":
        for value in values.values():
            if len(value) >= 6:
                print(f"::add-mask::{value}", flush=True)
    return values


class Tank:
    def __init__(self, values: dict[str, str]):
        key = values.get("TANK_API_KEY", "")
        if not key:
            raise SystemExit("SERVER_SETTINGS has no TANK_API_KEY")
        self.headers = {"User-Agent": AGENT, "Accept": "application/json", "X-Tank-Key": key,
                        "X-Tervory-User": ADMIN, "X-Tervory-Tenant": TENANT, "X-Tervory-Role": "org:admin"}
        if values.get("TANK_ACCESS_CLIENT_ID") and values.get("TANK_ACCESS_CLIENT_SECRET"):
            self.headers["CF-Access-Client-Id"] = values["TANK_ACCESS_CLIENT_ID"]
            self.headers["CF-Access-Client-Secret"] = values["TANK_ACCESS_CLIENT_SECRET"]

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        data = json.dumps(body).encode() if body is not None else None
        headers = {**self.headers, **({"Content-Type": "application/json"} if data else {})}
        request = urllib.request.Request(TANK + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=120) as reply:
                status, raw = reply.status, reply.read()
        except urllib.error.HTTPError as error:
            status, raw = error.code, error.read()
        try:
            loaded = json.loads(raw or b"{}")
        except ValueError:
            loaded = {"text": raw[:300].decode("utf-8", "replace")}
        return status, loaded if isinstance(loaded, dict) else {"value": loaded}

    def step(self, label: str, method: str, path: str, body: dict | None = None, *, ok=(200,)) -> dict:
        status, result = self.call(method, path, body)
        shown = {k: v for k, v in result.items() if k not in {"product_rows", "savings", "receipts", "fits", "fields"}}
        print(f"{label}: HTTP {status} {json.dumps(shown)[:700]}", flush=True)
        if status not in ok:
            raise SystemExit(f"{label} failed")
        return result


def admin(op: str) -> str:
    return "/v1/access/rig/admin/" + op


def check(tank: Tank) -> None:
    panel = tank.step("panel", "GET", "/v1/access/rig/admin")
    print(f"products={panel.get('products')} suggested_fits={len(panel.get('fits') or [])} "
          f"receipts={[{k: r.get(k) for k in ('provider', 'added', 'updated', 'rejected')} for r in (panel.get('receipts') or [])[:5]]}")


def rig(tank: Tank) -> None:
    tank.step("settings", "POST", admin("settings"),
              {"data": {"name": "Custom Nation", "email": "accounts@tervory.com", "theme": "custom-nation"}})
    tank.step("price rule", "POST", admin("price-rule"), {"data": {"margin_percent": "0", "shop_currency": "ZAR"}})
    contents = CATALOGUE.read_text(encoding="utf-8")
    feed = {"distributor": "catalogue", "site": SITE, "format": "json", "records_path": "products",
            "currency": "ZAR", "country": "ZA", "price_basis": "selling", "source": "ftp_export",
            "contents": contents, "encoding": "text"}
    preview = tank.step("mapping", "POST", admin("mapping"), {"data": feed})
    columns = {**(preview.get("columns") or {}), "url": "product_url"}
    tank.step("confirm mapping", "POST", admin("confirm-mapping"),
              {"data": {**feed, "columns": columns, "preview_id": preview.get("preview_id")}})
    result = tank.step("import", "POST", admin("import"), {"data": {**feed, "columns": columns}})
    if not result.get("ok"):
        raise SystemExit("import was rejected")
    panel = tank.call("GET", "/v1/access/rig/admin")[1]
    fits = panel.get("fits") or []
    approved = 0
    for fit in fits:
        status, _ = tank.call("POST", admin("approve"), {"data": {
            "part_sku": fit["part_sku"], "fits_sku": fit.get("fits_sku"), "fits_family": fit.get("fits_family")}})
        approved += status == 200
    print(f"fits approved: {approved} of {len(fits)}")
    key = tank.step("embed key", "POST", admin("embed-keys"), {"data": {"origins": [SITE]}})
    print(f"RIG_PUBLIC_KEY for {SITE}: {key.get('publishable_key', '')}")
    check(tank)


class Zinzan:
    """The Zin.Zan edge's admin routes, with Tank's own v1 assertion (zinzan_console.console_link)."""

    def __init__(self, values: dict[str, str]):
        self.key = values.get("TANK_KEY_RIG", "")
        if not self.key:
            raise SystemExit("SERVER_SETTINGS has no TANK_KEY_RIG")
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agents" / "_chassis"))
        from chassis.user_assertion import SignedUser, sign_assertion
        self.user, self.sign = SignedUser(TENANT, ADMIN, "admin"), sign_assertion
        derive = lambda label: base64.urlsafe_b64encode(hmac.new(
            self.key.encode(), f"zinzan-demo-store:{label}:{TENANT}".encode(), hashlib.sha256).digest()).decode().rstrip("=")
        self.publishable, self.admin = "rk_pub_" + derive("publishable"), "rk_admin_" + derive("admin")
        print(f"::add-mask::{self.admin}", flush=True)

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        raw = json.dumps(body).encode() if body is not None else b""
        headers = {"User-Agent": AGENT, "Accept": "application/json", "X-Tervory-Tenant": TENANT, "X-Rig-Key": self.admin,
                   "X-Tervory-User-Assertion": self.sign("rig", self.user, method, path, raw, key=self.key)}
        if raw:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(ZINZAN + path, data=raw or None, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=120) as reply:
                status, text = reply.status, reply.read()
        except urllib.error.HTTPError as error:
            status, text = error.code, error.read()
        try:
            loaded = json.loads(text or b"{}")
        except ValueError:
            loaded = {"text": text[:300].decode("utf-8", "replace")}
        return status, loaded if isinstance(loaded, dict) else {"value": loaded}

    def step(self, label: str, method: str, path: str, body: dict | None = None) -> dict:
        status, result = self.call(method, path, body)
        print(f"{label}: HTTP {status} {json.dumps(result)[:500]}", flush=True)
        if status != 200:
            raise SystemExit(f"{label} failed")
        return result


def zinzan_products() -> list[dict]:
    products = json.loads(CATALOGUE.read_text(encoding="utf-8"))["products"]
    return [{"sku": p["sku"], "name": p["name"], "brand": p["brand"], "category": p["category"],
             "price": p["price"], "currency": p["currency"], "image": p["image_url"],
             "url": QUOTE_URL}
            for p in products]


def zinzan_film(zz: Zinzan, film: str) -> None:
    zz.step("install", "PUT", "/v1/zinzan/admin/install", {
        "origins": ZINZAN_ORIGINS, "publishable_key": zz.publishable, "platform": "quote",
        "site": ZINZAN_ORIGINS[0], "name": "Custom Nation", "connection": {}, "quote_url": QUOTE_URL})
    for product in zinzan_products():
        zz.step("product " + product["sku"], "PUT", "/v1/zinzan/admin/products", product)
    raw = Path(film).read_bytes()
    draft = zz.step("film", "POST", "/v1/zinzan/admin/videos",
                    {"video_base64": base64.b64encode(raw).decode(), "rights_confirmed": True})
    print(f"ZINZAN_VIDEO={draft.get('id')} duration={draft.get('duration')} bytes={len(raw)}")
    print(f"ZINZAN_PUBLISHABLE_KEY={zz.publishable}")


def zinzan_dots(zz: Zinzan, video: str, moments: str) -> None:
    current = zz.step("draft", "GET", "/v1/zinzan/admin/videos/" + video)
    saved = zz.step("dots", "PUT", "/v1/zinzan/admin/videos/" + video,
                    {"revision": current.get("revision"), "moments": json.loads(moments)})
    print(f"published revision {saved.get('revision')} with {len(saved.get('moments') or [])} dots")
    print(f"ZINZAN_PUBLISHABLE_KEY={zz.publishable}")


def sealed(value: str, public_pem_b64: str) -> str:
    """RSA-OAEP (SHA-256) to a caller's public key, base64; the plain value never reaches the log."""
    import subprocess
    import tempfile
    pem = base64.b64decode(public_pem_b64, validate=True)
    if not pem.startswith(b"-----BEGIN PUBLIC KEY-----"):
        raise SystemExit("seal_to must be a base64 PEM public key")
    with tempfile.NamedTemporaryFile(suffix=".pem") as key:
        key.write(pem)
        key.flush()
        out = subprocess.run(["openssl", "pkeyutl", "-encrypt", "-pubin", "-inkey", key.name,
                              "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256"],
                             input=value.encode(), capture_output=True, check=True).stdout
    return base64.b64encode(out).decode()


def tngo_link(values: dict[str, str], seal_to: str) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent / "servers"))
    import signin_system_key
    from datetime import datetime, timezone
    master = values.get("TRIGGER_SIGNIN_MASTERKEY", "")
    token = values.get("ZINZAN_TNGO_SERVICE_TOKEN") or signin_system_key.secret(master, "ZINZAN_TNGO_SERVICE_TOKEN")
    print(f"::add-mask::{token}", flush=True)
    code = Zinzan(values).step("link code", "POST", "/v1/zinzan/admin/channel/link")
    link = code.get("link_code", "")
    print(f"::add-mask::{link}", flush=True)
    body = json.dumps({**TNGO_CHANNEL, "approved_by": "tervory-ops", "link_code": link,
                       "approved_at": datetime.now(timezone.utc).isoformat()}).encode()
    request = urllib.request.Request(TANK_PUBLIC + "/v1/services/tngo/zinzan/bind", data=body, method="POST",
                                     headers={"User-Agent": AGENT, "Content-Type": "application/json",
                                              "Authorization": "Bearer " + token})
    try:
        with urllib.request.urlopen(request, timeout=60) as reply:
            status, raw = reply.status, reply.read()
    except urllib.error.HTTPError as error:
        status, raw = error.code, error.read()
    print(f"bind: HTTP {status} {raw[:400].decode('utf-8', 'replace')}", flush=True)
    print(f"SEALED_ZINZAN_TNGO_SERVICE_TOKEN={sealed(token, seal_to)}")
    if status != 200:
        raise SystemExit("bind failed")


def zinzan_tngo(zz: Zinzan, film: str) -> None:
    draft = zz.step("film from TNGO", "POST", "/v1/zinzan/admin/videos",
                    {"tngo_video_id": film, "rights_confirmed": True})
    print(f"ZINZAN_VIDEO={draft.get('id')} duration={draft.get('duration')}")


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else "check"
    if mode in {"check", "rig"}:
        {"check": check, "rig": rig}[mode](Tank(settings()))
    elif mode == "zinzan-film" and len(argv) == 3:
        zinzan_film(Zinzan(settings()), argv[2])
    elif mode == "zinzan-dots" and len(argv) == 4:
        zinzan_dots(Zinzan(settings()), argv[2], argv[3])
    elif mode == "tngo-link" and len(argv) == 3:
        tngo_link(settings(), argv[2])
    elif mode == "zinzan-tngo" and len(argv) == 3:
        zinzan_tngo(Zinzan(settings()), argv[2])
    else:
        raise SystemExit(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
