/* Plays the signed live Mux manifest on emulated Pixel 7 (Chromium) and iPhone 15 (WebKit). */
const path = require('node:path');
const { chromium, webkit, devices } = require(path.join(process.cwd(), 'node_modules/playwright'));
const hls = require('node:fs').readFileSync(path.join(process.cwd(), 'node_modules/hls.js/dist/hls.min.js'), 'utf8');
const manifest = process.env.MANIFEST;
(async () => {
  const results = [];
  for (const [engine, name] of [[chromium, 'Pixel 7'], [webkit, 'iPhone 15']]) {
    const browser = await engine.launch();
    const page = await (await browser.newContext({ ...devices[name] })).newPage();
    await page.setContent('<video muted playsinline style="width:100%"></video>');
    await page.addScriptTag({ content: hls });
    const played = await page.evaluate(async (src) => {
      const video = document.querySelector('video');
      if (window.Hls && window.Hls.isSupported()) { const h = new window.Hls(); h.loadSource(src); h.attachMedia(video); }
      else video.src = src;
      await new Promise((ok, no) => { video.addEventListener('loadedmetadata', ok, { once: true }); setTimeout(() => no(new Error('no metadata')), 30000); });
      await video.play();
      await new Promise((ok) => setTimeout(ok, 4000));
      return { currentTime: video.currentTime, width: video.videoWidth, height: video.videoHeight, duration: video.duration };
    }, manifest);
    await browser.close();
    if (!(played.currentTime > 1 && played.width > 0)) throw new Error(name + ' did not play: ' + JSON.stringify(played));
    results.push({ device: name, ...played });
  }
  console.log(JSON.stringify({ format: 'zinzan-mux-live-phones/1', results }, null, 2));
})().catch((e) => { console.error(e.stack || e.message); process.exitCode = 1; });
