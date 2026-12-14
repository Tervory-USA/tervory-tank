/* Plays the signed live Mux manifest on emulated Pixel 7 (Google Chrome, which has H.264) and iPhone 15 (WebKit). */
const path = require('node:path');
const { chromium, webkit, devices } = require(path.join(process.cwd(), 'node_modules/playwright'));
const hls = require('node:fs').readFileSync(path.join(process.cwd(), 'node_modules/hls.js/dist/hls.min.js'), 'utf8');
const manifest = process.argv[2];
const phones = [[chromium, 'Pixel 7', { channel: 'chrome' }], [webkit, 'iPhone 15', {}]];
(async () => {
  const results = [];
  for (const [engine, name, options] of phones) {
    const browser = await engine.launch(options);
    try {
      const page = await (await browser.newContext({ ...devices[name] })).newPage();
      await page.setContent('<video muted playsinline style="width:100%"></video>');
      await page.addScriptTag({ content: hls });
      const played = await page.evaluate(async (src) => {
        const video = document.querySelector('video');
        let engine = 'native', failure = '';
        if (window.Hls && window.Hls.isSupported()) {
          engine = 'hls.js';
          const h = new window.Hls();
          h.on(window.Hls.Events.ERROR, (_, d) => { if (d.fatal) failure = d.type + '/' + d.details + (d.response ? ' ' + d.response.code : ''); });
          h.loadSource(src); h.attachMedia(video);
        } else video.src = src;
        video.addEventListener('error', () => { failure = 'media error ' + (video.error && video.error.code); });
        await new Promise((ok, no) => {
          video.addEventListener('loadedmetadata', ok, { once: true });
          const t = setInterval(() => { if (failure) { clearInterval(t); no(new Error(failure)); } }, 100);
          setTimeout(() => no(new Error('no metadata after 30 s ' + failure)), 30000);
        });
        await video.play();
        await new Promise((ok) => setTimeout(ok, 4000));
        return { engine, currentTime: video.currentTime, width: video.videoWidth, height: video.videoHeight, duration: video.duration };
      }, manifest);
      if (!(played.currentTime > 1 && played.width > 0)) throw new Error(name + ' did not play: ' + JSON.stringify(played));
      results.push({ device: name, ...played });
    } catch (e) {
      throw new Error(name + ': ' + e.message);
    } finally {
      await browser.close();
    }
  }
  console.log(JSON.stringify({ format: 'zinzan-mux-live-phones/1', results }, null, 2));
})().catch((e) => { console.error(e.message); process.exitCode = 1; });
