const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require(path.resolve("tests/trigger_browser_tools/node_modules/playwright"));
const local = path.resolve("tank/customer_widget");
const library = fs.readFileSync(path.join(local, "node_modules/oidc-client-ts/dist/browser/oidc-client-ts.min.js"));
const widget = fs.readFileSync(path.join(local, "widget.js"));
const site = "https://client.invalid";
const host = "https://widget.invalid";
const issuer = "https://customer-auth.tervory.com";
const words = Object.fromEntries(["sign_in", "sign_out", "consent_heading", "consent_body", "consent_yes",
  "consent_no", "marketing_opt_in", "withdraw_consent", "consent_version"].map(key => [key, key]));
const pageHtml = '<script defer data-widget-key="cw_pub_first" src="' + host + '/v1/customer-widget/assets/widget.js"></script>';

async function exercise(browser, mode) {
  const context = await browser.newContext();
  const page = await context.newPage();
  const log = [];
  page.on("console", message => log.push(message.text()));
  let challenge, nonce, consent = null, exchanged = 0, signedIn = false, approved = false;
  const requests = [];
  const unexpected = [];
  await context.route("**/*", async route => {
    const req = route.request();
    const url = new URL(req.url());
    const headers = {"Access-Control-Allow-Origin": site, "Access-Control-Allow-Headers": "Authorization,Content-Type"};
    const json = payload => route.fulfill({json: payload, headers});
    if (url.origin === site && url.pathname === "/") return route.fulfill({contentType: "text/html", body: pageHtml});
    if (url.origin === host) {
      if (url.pathname.endsWith("/widget.js")) return route.fulfill({contentType: "text/javascript", body: widget});
      if (url.pathname.endsWith("/oidc-client-ts.min.js")) return route.fulfill({contentType: "text/javascript", body: library});
      if (url.pathname.endsWith("/config")) return json({issuer, client_id: "widget-1", organization: "10001", wording: approved ? words : {}});
      if (url.pathname.endsWith("/session")) { signedIn = true; return json({choice: consent}); }
      if (url.pathname.endsWith("/consent") || url.pathname.endsWith("/withdraw")) {
        requests.push(req.postDataJSON());
        consent = url.pathname.endsWith("/withdraw") ? "withdrawn" : req.postDataJSON().consent ? "yes" : "no";
        return json({choice: consent});
      }
    }
    if (url.origin === issuer) {
      if (url.pathname.includes("openid-configuration")) return json({issuer, authorization_endpoint: issuer+"/authorize",
        token_endpoint: issuer+"/token", end_session_endpoint: issuer+"/logout", jwks_uri: issuer+"/keys"});
      if (url.pathname === "/authorize") {
        assert.equal(url.searchParams.get("code_challenge_method"), "S256");
        assert.equal(url.searchParams.get("response_type"), "code");
        challenge = url.searchParams.get("code_challenge");
        nonce = url.searchParams.get("nonce");
        const callback = new URL(url.searchParams.get("redirect_uri"));
        callback.searchParams.set("state", mode === "wrong-state" ? "unrecognised" : url.searchParams.get("state"));
        callback.searchParams.set("code", "test-code");
        return route.fulfill({contentType:"text/html", body:"<script>location.replace("+JSON.stringify(callback.href)+")</script>"});
      }
      if (url.pathname === "/token") {
        const data = new URLSearchParams(req.postData());
        assert.equal(data.get("grant_type"), "authorization_code");
        assert.equal(crypto.createHash("sha256").update(data.get("code_verifier")).digest("base64url"), challenge);
        exchanged++;
        const now = Math.floor(Date.now()/1000);
        const encode = value => Buffer.from(JSON.stringify(value)).toString("base64url");
        const token = [encode({alg:"RS256"}), encode({iss:issuer, aud:"widget-1", sub:"42", name:"Customer",
          nonce, iat:now, exp:now+300, auth_time:now}), "test-signature"].join(".");
        return json({access_token:"offline", token_type:"Bearer", expires_in:300, id_token:token});
      }
      if (url.pathname === "/logout") return route.fulfill({contentType:"text/html",body:"<script>location.replace("+JSON.stringify(site+"/")+")</script>"});
    }
    unexpected.push(req.url());
    return route.abort();
  });
  if (mode !== "popup") await context.addInitScript(() => {window.open = () => null;});
  const loaded = page.waitForResponse(r => r.url().endsWith("/oidc-client-ts.min.js"));
  await page.goto(site);
  await loaded;
  assert.equal(await page.locator("body").innerText(), "");
  approved = true;
  await page.reload();
  await page.getByRole("button", {name: "sign_in", exact:true}).click();
  if (mode === "wrong-state") {
    await page.waitForURL("**/?state=unrecognised&code=test-code");
    await page.waitForLoadState("networkidle");
    assert.equal(exchanged, 0);
    assert.equal(signedIn, false);
  } else {
    await page.getByText("Customer", {exact:false}).first().waitFor();
    await page.getByRole("button",{name:"consent_yes"}).waitFor();
    assert.equal(exchanged, 1);
    assert.equal(signedIn, true);
    assert.deepEqual(requests, []);
    await page.getByRole("button",{name:"consent_yes"}).click();
    await page.getByRole("button",{name:"withdraw_consent"}).click();
    await page.waitForFunction(() => !document.body.innerText.includes("withdraw_consent"));
    assert.deepEqual(requests, [{consent:true, consent_version:"consent_version", marketing:false}, {}]);
    assert.equal(await page.getByText("consent_body").count(), 0);
    assert.doesNotMatch(await page.locator("body").innerText(), /zitadel/i);
    await page.getByRole("button",{name:"sign_out"}).click();
    await page.getByRole("button",{name:"sign_in",exact:true}).waitFor();
  }
  assert.deepEqual(unexpected, []);
  assert.doesNotMatch(log.join("\n"), /zitadel/i);
  await context.close();
}

(async () => {
  const browser = await chromium.launch({executablePath:process.env.READ1_CHROMIUM_EXECUTABLE || undefined, args:["--host-resolver-rules=MAP * ~NOTFOUND"]});
  try {
    for (const mode of ["redirect", "popup", "wrong-state"]) await exercise(browser, mode);
  } finally {
    await browser.close();
  }
})().catch(error => {console.error(error); process.exitCode = 1;});
