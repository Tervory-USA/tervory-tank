/* A 60-second Zin.Zan Mux lease: the same claims as tank/moot_mux.py (sub, aud "v", exp, kid), masked in the log. */
const crypto = require('node:crypto');
const b64url = (v) => Buffer.from(typeof v === 'string' ? v : JSON.stringify(v)).toString('base64url');
function lease(playbackId) {
  const kid = process.env.ZINZAN_MUX_SIGNING_KEY_ID, pem = Buffer.from(process.env.ZINZAN_MUX_SIGNING_PRIVATE_KEY || '', 'base64');
  if (!kid || !pem.length) throw new Error('Zin.Zan Mux signing key is not configured');
  const body = b64url({ alg: 'RS256', typ: 'JWT', kid }) + '.' + b64url({ sub: playbackId, aud: 'v', exp: Math.floor(Date.now() / 1000) + 60 });
  const token = body + '.' + crypto.sign('RSA-SHA256', Buffer.from(body), pem).toString('base64url');
  console.log('::add-mask::' + token);
  return 'https://stream.mux.com/' + playbackId + '.m3u8?token=' + token;
}
module.exports = { lease };
