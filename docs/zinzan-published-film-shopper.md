# Tank published-film shopper authority

TNGO owns member authentication, published-film visibility and playback eligibility. On every shopping operation its server checks the session and eligibility, loads the channel ID from the published film, resolves the member's opaque cart and reads Tank's existing binding. Tank verifies TNGO's signed assertion of those facts and resolves the active binding to the enabled Zin.Zan tenant. Zin.Zan owns the reviewed timeline, SKU availability, member/cart association, idempotent mutation and revision-specific checkout action. All exchanges below are server-to-server over HTTPS.

## TNGO server → Tank

1. POST `/v1/services/tngo/zinzan/binding` with the established TNGO bearer service credential and JSON `{"channel_id":"<film-derived-channel>"}`. Stop when `binding` is null. Use its `binding_id` for the next request.
2. POST `/v1/services/tngo/zinzan/shopper` with the same bearer credential and a fresh Tank v1 `X-Tervory-User-Assertion` signed with that credential. Audience is `tngo-film-shopper`, tenant is the platform UUID `00000000-0000-0000-0000-000000000001`, role is `member`, user ID is the authenticated opaque member reference. Bind method, exact target and SHA-256 of the exact JSON bytes. The standard signer supplies issuance time and nonce.
3. Send exactly `binding_id` (UUID), `channel_id`, `film_id`, `cart_id` (nonempty whitespace-free strings up to 200 characters) and `operation` (one of `timeline.read`, `cart.add`, `cart.read`, `checkout.submit`). The member reference follows the same string limits. The caller derives these values on the server.
4. A 200 returns those five fields plus `member_id`, `tenant_id` (store UUID), `authority` (opaque, single use) and `expires_at` (UTC timestamp, 60 seconds from issue). Responses use `Cache-Control: no-store`. Keep this entire envelope on the server.

## Zin.Zan server → Tank

POST `/v1/agents/zinzan/shopper/verify` with the five scope fields, `member_id`, `tenant_id` and `authority`. Omit `expires_at`. Use the existing Zin.Zan edge dispatcher with the store tenant as both tenant and request identity. It supplies `Idempotency-Key: <tenant UUID>` and a fresh v1 assertion signed by the existing Rig product key, audience/user `zinzan-edge`, role `service`. Compare the operation, member, requested film, binding, actual store and resolved cart to the operation being performed. Verification consumes one grant. A 200 returns the seven scope/identity fields, with no credential. Authorize only that operation. For checkout, independently validate the offered action ID, required input, expiry and exact current cart revision before any side effect.

Get fresh Tank authority for every call, including retries. Preserve the **cart mutation's** original idempotency key for retries. A lost verification response requires fresh authority. Release or rebind invalidates outstanding grants. The verifier also checks store enablement at consumption.

| HTTP | Meaning |
| --- | --- |
| 401 | Missing, invalid, expired or already-used signed assertion |
| 403 | Bad TNGO bearer, wrong actor role, unavailable/disabled binding, scope mismatch, or expired/used grant |
| 409 | Edge request identity differs from body tenant |
| 422 | Invalid fields, extra fields, malformed UUID or unsupported operation |
| 503 | TNGO service token missing or required channel RLS unavailable |

## Runnable redacted example

From the Tank root, run the following against disposable PostgreSQL 16 using the repository test environment. The test provisions a binding, generates ephemeral credentials, signs the exact request bytes for both servers, verifies the fragrance grant, and exercises expiry, release and replay. It prints no credentials.

```sh
python -m pytest -q tests/test_zinzan_shopper.py
```

Set `POOL_SCHEMA_DATABASE_URL` to a disposable PostgreSQL superuser connection if local `initdb` is unavailable. Example issue body with fixture identifiers:

```json
{"binding_id":"00000000-0000-4000-8000-000000000042","channel_id":"channel-a","film_id":"published-fragrance","cart_id":"member-cart","operation":"cart.add"}
```

Apply Tank's additive startup schema and enable the store's existing Zin.Zan grant before calling these endpoints. On the receiving side, apply Zin.Zan migration 0006 before enabling keyed cart adds. The integrated receipt requires the same real publication through the member server, reviewed timeline, confirmed line, retry, fresh cart read and permitted checkout transition.
