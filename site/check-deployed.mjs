// Smoke checks for a deployed site Worker. Read-only: the one form post is an
// invalid address, which is refused and never stored.
//   node check-deployed.mjs <https://worker address> [--www https://www.tervory.com]
const base = process.argv[2];
const wwwIndex = process.argv.indexOf("--www");
const www = wwwIndex > 0 ? process.argv[wwwIndex + 1] : null;
if (!base || !/^(?:https:\/\/|http:\/\/127\.0\.0\.1:)/.test(base)) {
  console.error("usage: check-deployed.mjs https://<worker address> [--www https://www.tervory.com]");
  process.exit(2);
}
const failures = [];
const check = (condition, message) => { if (condition) console.log(`ok   ${message}`); else { failures.push(message); console.error(`FAIL ${message}`); } };
const get = (path, init = {}, origin = base) => fetch(new URL(path, origin), { redirect: "manual", signal: AbortSignal.timeout(30000), ...init });

try {
  const home = await get("/");
  const homeText = await home.text();
  check(home.status === 200 && homeText.includes("Get early access") && homeText.includes("Join the list"), `/ ${home.status} with the release form`);
  for (const path of ["/rig", "/robots.txt", "/sitemap.xml", "/brand/base-on-light.png"]) {
    const response = await get(path);
    await response.arrayBuffer();
    check(response.status === 200, `${path} ${response.status}`);
  }
  const internal = await get("/internal/ammosync");
  await internal.arrayBuffer();
  check(internal.status === 200 && internal.headers.get("x-robots-tag") === "noindex, nofollow", `/internal/ammosync ${internal.status} noindex`);
  const missing = await get("/no-such-page");
  check(missing.status === 404 && (await missing.text()) === "Not found", `/no-such-page ${missing.status}`);
  const refused = await get("/api/release-notice", { method: "POST",
    headers: { accept: "application/json", "content-type": "application/json" }, body: JSON.stringify({ email: "not-an-email" }) });
  const refusedBody = await refused.json().catch(() => null);
  check(refused.status === 400 && refusedBody?.stored === false, `invalid release-notice post ${refused.status}, not stored`);
  const getForm = await get("/api/release-notice", { headers: { accept: "text/html" } });
  await getForm.arrayBuffer();
  check(getForm.status === 405, `GET /api/release-notice ${getForm.status}`);
  if (www) {
    const redirect = await get("/rig?from=smoke", {}, www);
    check(redirect.status === 308 && redirect.headers.get("location") === "https://tervory.com/rig?from=smoke", `www ${redirect.status} to the apex`);
  }
} catch (error) {
  check(false, `request failed: ${error.message}`);
}
if (failures.length) { console.error(`${failures.length} check(s) failed`); process.exit(1); }
console.log("Deployed site checks passed.");
