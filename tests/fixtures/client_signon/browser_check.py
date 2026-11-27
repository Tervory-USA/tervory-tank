"""Run shipped sign-up and selection components against the live ASGI handlers and disposable DB."""
import json
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI
import httpx
from playwright.async_api import async_playwright

import client_signon
import command
import signon_registration as registration
from fixtures.client_signon.native import Directory
from trigger_signin_fakes import native_provider
from trigger_signin_guard import TriggerSigninMiddleware


async def journey(pool, runtime, monkeypatch, width, tmp):
    fixture_dir = Path(__file__).resolve().parent
    root = fixture_dir.parents[2]
    browser_tools = root / "tests/browser/node_modules"
    fixture = json.loads((fixture_dir / "registration.json").read_text())
    store = json.loads((fixture_dir / "store.json").read_text())
    import access
    async def retailer(actor, operation, data):
        assert operation == "commerce-connect" and data == {}
        return {"platform": store["platform"], "site": store["site"]}
    monkeypatch.setattr(access, "rig_request", retailer)
    words = json.loads((fixture_dir / "browser.json").read_text())
    terms = json.loads((fixture_dir / "terms.json").read_text())["version"]
    for name, value in fixture["policy"].items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("CLIENT_SIGNON_TERMS_VERSION", terms)
    for module in (registration, client_signon, command):
        monkeypatch.setattr(module, "db", lambda: pool)
    provider = native_provider(monkeypatch, {})
    project = registration.config("us-east")["project_id"]
    await pool.execute("INSERT INTO tank.trigger_signin_config VALUES('us-east',$1,$2,$2,$3)", provider.issuer, provider.claims["aud"], project)
    directory = Directory()
    monkeypatch.setattr(registration, "native_client", lambda: httpx.AsyncClient(
        base_url=provider.issuer, transport=httpx.MockTransport(directory)))
    app = FastAPI()
    app.include_router(registration.router)
    app.include_router(client_signon.router)
    app.add_middleware(TriggerSigninMiddleware)
    bundle = tmp / "browser.js"
    deps = root / "workspace/node_modules"
    subprocess.run([browser_tools / ".bin/esbuild", fixture_dir / "browser.tsx", "--bundle", "--jsx=automatic",
                    "--define:process.env.NODE_ENV=\"production\"", f"--alias:react={deps}/react",
                    f"--alias:react-dom={deps}/react-dom", f"--outfile={bundle}"], check=True, capture_output=True)
    html = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport"
        content="width=device-width, initial-scale=1"><title>Sign-on test</title></head>
        <body><div id="root"></div><script>window.wording=WORDS;</script><script src="/browser.js"></script></body></html>""".replace("WORDS", json.dumps(words))
    authenticated = {}
    errors, urls, logs, timings = [], [], [], {}
    started = time.monotonic()
    last = started

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver",
                                 headers={"x-tank-key": runtime.TANK_API_KEY}) as service, async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=shutil.which("chromium"))
        try:
            page = await browser.new_page(viewport={"width": width, "height": 900})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            def console(message):
                logs.append(message.text)
                if message.type == "error":
                    errors.append(message.text)
            page.on("console", console)

            async def route(req):
                request = req.request
                urls.append(request.url)
                path = urlsplit(request.url).path
                if path in {"/sign-up", "/onboarding/client"}:
                    return await req.fulfill(body=html, content_type="text/html")
                if path == "/browser.js":
                    return await req.fulfill(path=str(bundle), content_type="text/javascript")
                if path == "/sign-up/submit":
                    target = "/v1/workspace/registration"
                    headers = {"x-signon-address": fixture["addresses"][0]}
                elif path.startswith("/api/workspace/signon/"):
                    target = path.replace("/api/workspace/", "/v1/workspace/", 1)
                    if path == "/api/workspace/signon/store":
                        target = "/v1/workspace/signon/store-status"
                    headers = authenticated
                else:
                    raise AssertionError(path)
                answer = await service.request(request.method, target, headers={**headers, "content-type": "application/json"}, content=request.post_data_buffer)
                assert answer.is_success, (path, answer.status_code, answer.text)
                await req.fulfill(status=answer.status_code, body=answer.content, content_type="application/json")
            await page.route("**/*", route)

            async def measure(name):
                nonlocal last
                await page.add_script_tag(path=str(browser_tools / "axe-core/axe.min.js"))
                await page.screenshot(path=str(tmp / f"{name}-{width}.png"))
                findings = await page.evaluate("async () => (await axe.run(document)).violations.map(v => v.id)")
                assert not findings, (name, findings)
                now = time.monotonic()
                timings[name] = round((now-last)*1000)
                last = now

            await page.goto("http://localhost/sign-up")
            person = fixture["admin"]
            for field in ("first_name", "last_name", "email"):
                await page.get_by_label(words[field], exact=True).fill(person[field])
            await measure("registration_form")
            await page.get_by_role("button", name=words["submit"]).click()
            await page.get_by_role("status").filter(has_text=words["check_email"]).wait_for()
            await measure("invitation_sent")
            org, subject = directory.sent[0]
            tenant = await pool.fetchval("SELECT tenant_id FROM tank.trigger_signin_organisations WHERE org_id=$1", org)
            assert registration.config("us-east")["organisations"][org] == str(tenant)
            provider.claims["email_verified"] = True
            authenticated.update(provider.workspace_headers(subject, tenant))
            await page.goto("http://localhost/onboarding/client")
            await page.get_by_role("heading", name=words["organisation"]).wait_for()
            await page.reload()
            await page.get_by_role("heading", name=words["organisation"]).wait_for()
            await measure("organisation_resume")
            await page.get_by_role("button", name=words["continue"]).click()
            await page.get_by_label(words["product.zinzan"]).wait_for()
            await page.reload()
            await page.get_by_label(words["product.zinzan"]).check()
            if width == 1440:
                await page.get_by_label(words["product.rig"]).check()
            await page.get_by_label(words["accept_terms"]).check()
            await measure("product_selection_resume")
            await page.get_by_role("button", name=words["continue"]).click()
            await page.get_by_role("heading", name=words["store"]).wait_for(timeout=7000)
            await page.reload()
            await page.get_by_role("heading", name=words["store"]).wait_for(timeout=7000)
            await page.get_by_text(store["site"], exact=False).wait_for()
            await page.get_by_role("heading", name=words["catalogue"]).wait_for()
            await measure("grants_saved")
            await page.get_by_text(words["setup_summary"], exact=True).click()
            await page.get_by_text(words["device_test"], exact=True).wait_for()
            assert await page.get_by_text(words["unverified"], exact=True).count() == 4
            await measure("setup_summary")
            assert not errors
            assert all(value not in url for value in person.values() if len(value) > 1 for url in urls)
            assert all(person["email"] not in message for message in logs)
            assert not await page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
        finally:
            await browser.close()
    timings["total"] = round((time.monotonic()-started)*1000)
    return timings
