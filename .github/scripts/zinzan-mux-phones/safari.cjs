/* Plays a freshly signed live Mux manifest in Safari on macOS: the WebKit and AVFoundation HLS
   stack iPhones use (Playwright's WebKit build has no H.264 or native HLS). Drives safaridriver
   over W3C WebDriver on port 4444. Usage: safari.cjs <playback ID> */
const { lease } = require('./lease.cjs');
const base = 'http://127.0.0.1:4444';
async function wd(method, path, body) {
  const r = await fetch(base + path, { method, headers: { 'content-type': 'application/json' }, body: body && JSON.stringify(body) });
  const j = await r.json();
  if (!r.ok) throw new Error(path + ': ' + JSON.stringify(j.value && j.value.message || j));
  return j.value;
}
(async () => {
  let id;
  try {
    for (let i = 0; i < 30; i++) { try { await wd('GET', '/status'); break; } catch { await new Promise((ok) => setTimeout(ok, 500)); } }
    id = (await wd('POST', '/session', { capabilities: { alwaysMatch: { browserName: 'safari' } } })).sessionId;
    await wd('POST', `/session/${id}/timeouts`, { script: 60000 });
    await wd('POST', `/session/${id}/window/rect`, { width: 393, height: 852 });
    const manifest = lease(process.argv[2]);
    const played = await wd('POST', `/session/${id}/execute/async`, { args: [manifest], script: `
      const [src, done] = arguments;
      const video = document.createElement('video'); video.muted = true; video.playsInline = true; (document.body || document.documentElement).appendChild(video);
      const fail = (m) => done({ error: m });
      video.addEventListener('error', () => fail('media error ' + (video.error && video.error.code)));
      const t = setTimeout(() => fail('no metadata after 30 s'), 30000);
      video.addEventListener('loadedmetadata', async () => {
        clearTimeout(t);
        try { await video.play(); } catch (e) { return fail('play: ' + e.message); }
        setTimeout(() => done({ engine: 'native HLS', currentTime: video.currentTime, width: video.videoWidth, height: video.videoHeight, duration: video.duration }), 4000);
      }, { once: true });
      video.src = src;` });
    if (played.error || !(played.currentTime > 1 && played.width > 0)) throw new Error('Safari did not play: ' + JSON.stringify(played));
    console.log(JSON.stringify({ format: 'zinzan-mux-live-phones/1', results: [{ device: 'Safari (iPhone media stack)', ...played }] }, null, 2));
  } finally {
    if (id) await wd('DELETE', `/session/${id}`).catch(() => {});
  }
})().catch((e) => { console.error(e.message); process.exitCode = 1; });
