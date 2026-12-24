// Phase 0 browser checks against proto_server.py. Usage: node browser_test.cjs <port> <chrome path> <label>
const { chromium } = require(process.env.PLAYWRIGHT || 'playwright');
const [port, exe, label] = process.argv.slice(2);
const base = `http://127.0.0.1:${port}`;

(async () => {
  const browser = await chromium.launch({ executablePath: exe, args: ['--autoplay-policy=no-user-gesture-required'] });
  const page = await browser.newPage();
  await page.goto(base + '/');
  const out = { browser: label, version: browser.version() };

  // What the browser says it can play.
  out.support = await page.evaluate(() => {
    const v = document.createElement('video');
    const types = {
      'mp4 h264/aac': 'video/mp4; codecs="avc1.640028, mp4a.40.2"',
      'mp4 h264 hi10': 'video/mp4; codecs="avc1.6E0028"',
      'mp4 hevc main10': 'video/mp4; codecs="hvc1.2.4.L120.90"',
      'mp4 hevc main': 'video/mp4; codecs="hvc1.1.6.L120.90"',
      'mp4 ac3': 'audio/mp4; codecs="ac-3"',
      'mp4 eac3': 'audio/mp4; codecs="ec-3"',
      'webm vp9/opus': 'video/webm; codecs="vp9, opus"',
      'mp4 av1': 'video/mp4; codecs="av01.0.08M.08"',
      'matroska': 'video/x-matroska',
    };
    const r = {};
    for (const [k, t] of Object.entries(types))
      r[k] = { canPlay: v.canPlayType(t) || 'no', mse: window.MediaSource ? MediaSource.isTypeSupported(t) : null };
    return r;
  });

  // Direct play and seeking.
  out.direct = {};
  for (const name of ['h264_aac.mp4', 'vp9_opus.webm', 'h264_aac.mkv', 'hevc10_aac.mkv', 'h264hi10_aac.mkv']) {
    await page.goto(base + '/');
    try {
      const meta = await page.evaluate((n) => Promise.race([
        window.playFile(n), new Promise((_, b) => setTimeout(() => b('timeout'), 8000))]), name);
      const seek = await page.evaluate(() => new Promise((ok) => {
        const v = document.getElementById('v'); const t0 = performance.now();
        v.onseeked = () => ok({ to: v.currentTime, ms: Math.round(performance.now() - t0) });
        v.currentTime = 15;
      }));
      const played = await page.evaluate(() => new Promise((ok) => {
        const v = document.getElementById('v'); v.play().then(() => setTimeout(() =>
          ok({ t: v.currentTime, decoded: v.getVideoPlaybackQuality().totalVideoFrames }), 1500), (e) => ok({ err: String(e) }));
      }));
      out.direct[name] = { ok: true, ...meta, seek, played };
    } catch (e) {
      out.direct[name] = { ok: false, error: String(e) };
    }
  }
  const log = await (await page.request.get(base + '/api/video/log')).json();
  out.rangeRequests = log.filter((l) => l[1] === 'file' && l[2] === 'h264_aac.mp4').length;

  // HLS through hls.js.
  out.hls = {};
  for (const [name, mode] of [['h264_aac.mkv', 'copy'], ['h264_ac3.mkv', 'audio'], ['h264_ac3.mkv', 'copy'],
                              ['hevc10_aac.mkv', 'full'], ['h264hi10_aac.mkv', 'full']]) {
    await page.goto(base + '/');
    try {
      const r = await page.evaluate(([n, m]) => Promise.race([
        window.playHls(n, m), new Promise((_, b) => setTimeout(() => b('timeout'), 40000))]), [name, mode]);
      const seek = await page.evaluate(() => new Promise((ok) => {
        const v = document.getElementById('v');
        const done = () => ok({ to: v.currentTime });
        setTimeout(() => { v.onseeked = done; v.currentTime = 14; }, 3000);
        setTimeout(() => ok({ to: v.currentTime, note: 'no seeked event' }), 15000);
      }));
      const played = await page.evaluate(() => new Promise((ok) => {
        const v = document.getElementById('v'); v.play().then(() => setTimeout(() =>
          ok({ t: v.currentTime, decoded: v.getVideoPlaybackQuality().totalVideoFrames, audioTracks: window.hls.audioTracks.length }), 2000),
          (e) => ok({ err: String(e) }));
      }));
      out.hls[`${name} ${mode}`] = { ok: true, ...r, seek, played };
    } catch (e) {
      out.hls[`${name} ${mode}`] = { ok: false, error: String(e) };
    }
  }
  out.jobs = await (await page.request.get(base + '/api/video/jobs')).json();

  // Subtitles as WebVTT tracks.
  await page.goto(base + '/');
  out.subs = await page.evaluate(async () => {
    const v = document.getElementById('v');
    await window.playFile('h264_aac.mp4');
    const r = {};
    for (const [label, q] of [['external srt', 'track=subs.srt'], ['external ass', 'track=subs.ass'],
                              ['embedded srt', 'track=s:0'], ['embedded ass', 'track=s:1']]) {
      const t = document.createElement('track');
      t.kind = 'subtitles'; t.label = label; t.src = '/api/video/vtt?name=h264_subs.mkv&' + q;
      v.appendChild(t); t.track.mode = 'hidden';
      await new Promise((ok) => { t.onload = ok; t.onerror = ok; setTimeout(ok, 5000); });
      const cues = t.track.cues ? [...t.track.cues] : [];
      r[label] = { cues: cues.length, first: cues[0] ? cues[0].text : null };
    }
    return r;
  });

  console.log(JSON.stringify(out, null, 1));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
