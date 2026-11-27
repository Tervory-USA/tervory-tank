const assert = require('node:assert/strict');
const path = require('node:path');
process.env.COMMAND_TEST_TOOLS = path.join(__dirname, '../../../workspace/node_modules');
const { workspace } = require('../../command_acceptance_20261031/workspace_loader.cjs');
const fixture = require('./registration.json');

async function run() {
  const env = {
    TANK_URL: 'https://us.example.invalid', TANK_API_KEY: 'offline-us', TANK_CONTENT_API_KEY_US: '',
    CLIENT_SIGNON_INGRESS_KEY: 'offline-ingress', CLIENT_SIGNON_REGISTRATION_ENABLED: 'true',
  };
  let sent = 0;
  const fetch = async (input, init) => {
    assert.equal(String(input), 'https://us.example.invalid/v1/workspace/registration');
    assert.equal(init.method, 'POST');
    const headers = new Headers(init.headers);
    assert.equal(headers.get('x-tank-key'), env.TANK_API_KEY);
    assert.equal(headers.get('x-signon-address'), fixture.addresses[0]);
    assert.deepEqual(JSON.parse(init.body), fixture.admin);
    sent++;
    return Response.json({}, { status: 202 });
  };
  const load = workspace({ env, fetch });
  const { registrationHeaders } = load('edge/registration.ts');
  for (const [host, route, method, extra, permitted] of [
    ['app.tervory.com', '/sign-up/submit', 'POST', {}, true],
    ['app.tervory.com', '/sign-up/submit', 'GET', {}, false],
    ['app.tervory.com', '/sign-up/submit', 'POST', { 'cf-worker': 'another.example.invalid' }, false],
    ['app.tervory.com', '/api/workspace/signon/products', 'POST', {}, false],
    ['other.example.invalid', '/sign-up/submit', 'POST', {}, false],
  ]) {
    const request = new Request('https://' + host + route, { method, headers: {
      'cf-connecting-ip': fixture.addresses[0], 'x-signon-ingress': 'untrusted', ...extra,
    }});
    const headers = new Headers(request.headers);
    registrationHeaders(request, headers, env.CLIENT_SIGNON_INGRESS_KEY);
    assert.equal(headers.get('x-signon-ingress'), permitted ? env.CLIENT_SIGNON_INGRESS_KEY : null);
  }
  const { POST } = load('app/sign-up/submit/route.ts');
  function submit(overrides) {
    return POST(new Request('https://app.tervory.com/sign-up/submit', {
      method: 'POST', headers: { host: 'app.tervory.com', origin: 'https://app.tervory.com',
        'content-type': 'application/json', 'cf-connecting-ip': fixture.addresses[0],
        'x-signon-ingress': env.CLIENT_SIGNON_INGRESS_KEY, ...overrides }, body: JSON.stringify(fixture.admin),
    }));
  }
  for (const bad of [{ origin: 'https://other.example.invalid' }, { 'x-signon-ingress': '' }, { 'cf-connecting-ip': '' }]) {
    assert.equal((await submit(bad)).status, 403);
  }
  assert.equal(sent, 0);
  const reply = await submit({});
  assert.equal(reply.status, 202);
  assert.equal((await reply.json()).key, 'signon.check_email');
  assert.equal(sent, 1);
  env.CLIENT_SIGNON_REGISTRATION_ENABLED = 'false';
  assert.equal((await submit({})).status, 404);
  assert.equal(sent, 1);
}
run().catch(error => { console.error(error); process.exitCode = 1; });
