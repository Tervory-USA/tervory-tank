// tervory.com on Cloudflare Workers: the same responses as server.mjs, with the
// static export (out/) served from Workers assets and no server behind it.
//   - www.tervory.com: 308 to https://tervory.com, path and query kept verbatim.
//   - POST /api/release-notice: the same validation, pages and JSON as server.mjs;
//     each address is one private R2 object (RELEASE_SIGNUPS), written once and
//     read back before "Saved" is shown. Addresses are never logged.
//   - Pages: exact file, then <path>.html, then <path>/index.html; misses are
//     the same plain "Not found"; /internal carries noindex. Cloudflare's edge
//     applies gzip/brotli to text responses.
import { normalizeEmail } from "../release-email.mjs";

function page(result) {
  const saved = result.stored === true;
  const title = saved ? "Saved" : "Not saved";
  const message = saved
    ? "Saved. We'll email this address when we release."
    : "That address was not saved. Try again.";
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>${title} — Tervory AI</title>
</head>
<body style="margin:0;background:#fff;color:#001840;font-family:Inter,system-ui,sans-serif">
<main style="max-width:40rem;padding:4rem 1.5rem">
<p style="margin:0 0 1rem;font-family:ui-monospace,monospace;font-size:12px;letter-spacing:.08em;text-transform:uppercase">Tervory</p>
<h1 style="margin:0 0 1rem;font-weight:300;font-size:2.5rem">${title}.</h1>
<p style="margin:0 0 1.5rem;font-size:1.05rem;line-height:1.5">${message}</p>
<p style="margin:0"><a href="/" style="color:#001840">Back to the homepage</a></p>
</main>
</body>
</html>`;
}

function wantsHtml(request) {
  const type = request.headers.get("content-type") || "";
  if (type.includes("application/json")) return false;
  return (request.headers.get("accept") || "").includes("text/html");
}

function sendResult(result, html) {
  if (html) {
    return new Response(page(result), { status: result.status, headers: {
      "content-type": "text/html; charset=utf-8", "cache-control": "no-store", "x-robots-tag": "noindex, nofollow",
    } });
  }
  return new Response(JSON.stringify({ stored: result.stored === true }), { status: result.status, headers: {
    "content-type": "application/json; charset=utf-8", "cache-control": "no-store",
  } });
}

class TooLarge extends Error {}

async function readBody(request) {
  if (!request.body) return "";
  const reader = request.body.getReader();
  const chunks = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > 4096) { await reader.cancel(); throw new TooLarge(); }
    chunks.push(value);
  }
  const body = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) { body.set(chunk, offset); offset += chunk.byteLength; }
  return new TextDecoder().decode(body);
}

function emailFrom(request, raw) {
  const type = request.headers.get("content-type") || "";
  if (type.includes("application/json")) {
    const body = JSON.parse(raw);
    return body && typeof body.email === "string" ? body.email : "";
  }
  return new URLSearchParams(raw).get("email") || "";
}

async function keyFor(email) {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(email)));
  return `release-signups/${Array.from(digest, byte => byte.toString(16).padStart(2, "0")).join("")}.json`;
}

export async function storeAddress(bucket, email) {
  const clean = normalizeEmail(email);
  if (!clean) return { status: 400, stored: false };
  try {
    const key = await keyFor(clean);
    if (await bucket.head(key)) return { status: 200, stored: true };
    // Written once: a concurrent duplicate keeps the first record.
    await bucket.put(key, JSON.stringify({ email: clean, at: new Date().toISOString() }),
      { httpMetadata: { contentType: "application/json" }, onlyIf: { etagDoesNotMatch: "*" } });
    const saved = await bucket.get(key);
    if (!saved || (await saved.json()).email !== clean) return { status: 500, stored: false };
    return { status: 200, stored: true };
  } catch {
    return { status: 500, stored: false };
  }
}

async function asset(env, request, pathname) {
  const url = new URL(request.url);
  url.pathname = pathname;
  url.search = "";
  const response = await env.ASSETS.fetch(new Request(url, { method: request.method, headers: request.headers }));
  return response.status === 200 ? response : null;
}

function encodedPath(pathname) {
  return pathname.split("/").map(part => encodeURIComponent(part)).join("/");
}

async function servePage(request, env, url) {
  let decoded;
  try { decoded = decodeURIComponent(url.pathname); } catch { decoded = null; }
  if (decoded === null || decoded.includes("\0") || decoded.split("/").includes("..")) return null;
  const target = decoded === "/" ? "/index.html" : decoded;
  const tries = [target];
  if (!/\.[^/.]+$/.test(target.split("/").pop() || "")) tries.push(`${target}.html`, `${target.replace(/\/$/, "")}/index.html`);
  for (const pathname of tries) {
    const found = await asset(env, request, encodedPath(pathname));
    if (found) return found;
  }
  return null;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    try {
      if (/^www\.tervory\.com\.?(?::\d+)?$/i.test(url.host)) {
        return new Response(null, { status: 308, headers: { location: `https://tervory.com${url.pathname}${url.search}` } });
      }
      if (url.pathname === "/api/release-notice") {
        if (request.method !== "POST") {
          console.log(`${request.method} ${url.pathname} 405`);
          return sendResult({ status: 405, stored: false }, wantsHtml(request));
        }
        let email = "";
        try {
          email = emailFrom(request, await readBody(request));
        } catch {
          console.log(`POST ${url.pathname} 400`);
          return sendResult({ status: 400, stored: false }, wantsHtml(request));
        }
        const result = await storeAddress(env.RELEASE_SIGNUPS, email);
        console.log(`POST ${url.pathname} ${result.status}`);
        return sendResult(result, wantsHtml(request));
      }
      if (request.method !== "GET" && request.method !== "HEAD") {
        return new Response("Method not allowed", { status: 405, headers: { "content-type": "text/plain; charset=utf-8" } });
      }
      const found = await servePage(request, env, url);
      if (!found) {
        console.log(`${request.method} ${url.pathname} 404`);
        return new Response("Not found", { status: 404, headers: { "content-type": "text/plain; charset=utf-8" } });
      }
      if (!url.pathname.startsWith("/internal")) return found;
      const headers = new Headers(found.headers);
      headers.set("x-robots-tag", "noindex, nofollow");
      return new Response(found.body, { status: found.status, headers });
    } catch {
      console.log(`${request.method} ${url.pathname} 500`);
      return sendResult({ status: 500, stored: false }, wantsHtml(request));
    }
  },
};
