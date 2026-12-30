// By-hand browser check: a running `video-shelf ui` over tests/fixtures/make_library.sh, in branded Chrome
// (Playwright's Chromium has no H.264 or AAC). See tests/e2e/README.md.
// Usage: node tests/e2e/check.cjs <port> [chrome path]
const fs = require("fs");
const path = require("path");
const { chromium } = require(process.env.PLAYWRIGHT || "playwright");

const [port, exe = "/usr/bin/google-chrome"] = process.argv.slice(2);
const base = `http://127.0.0.1:${port}`;
const playableSrc = fs.readFileSync(path.join(__dirname, "../../web/src/playable.js"), "utf8").replace(/^export /gm, "");
let failed = 0;
const check = (ok, what) => {
  console.log(`${ok ? "ok  " : "FAIL"} ${what}`);
  if (!ok) failed++;
};

(async () => {
  const browser = await chromium.launch({ executablePath: exe, args: ["--autoplay-policy=no-user-gesture-required"] });
  const page = await browser.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.goto(base + "/");
  await page.addScriptTag({ content: playableSrc });
  const api = (p) => page.evaluate((u) => fetch(u).then((r) => r.json()), p);

  const { series } = await api("/api/video/series");
  const show = series.find((s) => s.title === "Test Show");
  check(show && series.length === 2, `two series, Test Show among them (${series.map((s) => s.title)})`);
  const d = await api(`/api/video/show?id=${show.id}`);
  const eps = d.seasons.flatMap((s) => s.episodes);
  const byName = Object.fromEntries(eps.map((e) => [e.name, e]));

  // What this browser can play, decided before playing. Expected on Linux Chrome (phase 0).
  const expected = {
    "Test.Show.S01E01.Pilot.720p.WEB.mp4": "direct",
    "Test.Show.S01E02.mkv": "direct",
    "Test.Show.S01E03.mkv": "convert",
    "Test.Show.S01E04.mkv": process.env.HEVC === "1" ? "direct" : "convert",
    "Test.Show.S01E05.mkv": "direct",
    "Test.Show.S02E01.webm": "direct",
    "Test.Show.S02E02.mkv": "direct", // FLAC
    "Test.Show.S02E03.mkv": "direct", // Opus
    "Test.Show.S02E04.mkv": "convert", // E-AC3
    "Test.Show.S02E05.mkv": "convert", // DTS
    "Test.Show.S02E06.ts": "convert", // H.264/AAC in MPEG-TS: repackaged
  };
  for (const [name, want] of Object.entries(expected)) {
    const got = await page.evaluate((ep) => playable(ep), byName[name]);
    check(got.kind === want, `${name}: ${got.kind}${got.reason ? ` (${got.reason})` : ""}, expected ${want}`);
  }

  // Every "direct" one really decodes picture and sound through /api/video/stream, and every "convert"
  // one that opens decodes picture but no sound: the verdict matches what the browser does. Its converted
  // copy then plays with sound.
  const play = (url) =>
    page.evaluate(
      (src) =>
        new Promise((ok) => {
          const v = document.createElement("video");
          document.body.appendChild(v);
          v.onerror = () => ok({ err: v.error && v.error.code });
          v.onloadedmetadata = () => {
            v.currentTime = 10;
            v.onseeked = () =>
              v.play().then(
                () => setTimeout(() => ok({ t: v.currentTime, frames: v.getVideoPlaybackQuality().totalVideoFrames, audio: v.webkitAudioDecodedByteCount }), 1500),
                (e) => ok({ err: String(e) }),
              );
          };
          v.src = src;
          setTimeout(() => ok({ err: "timeout" }), 10000);
        }),
      url,
    );
  const convert = (id, audio, video) =>
    page.evaluate(async (body) => {
      for (let i = 0; i < 300; i++) {
        const r = await fetch("/api/video/convert", { method: "POST", headers: { "Content-Type": "application/json" }, body });
        const a = await r.json();
        if (a.state !== "waiting" && a.state !== "running") return a.state;
        await new Promise((ok) => setTimeout(ok, 200));
      }
      return "timeout";
    }, JSON.stringify({ id, audio, video }));
  const one = async ([name, want]) => {
    if (want === "no") return;
    const id = byName[name].id;
    const got = await page.evaluate((ep) => playable(ep), byName[name]);
    if (!name.endsWith(".ts") && !got.video) {
      const r = await play(`/api/video/stream?id=${id}`);
      const sound = want === "direct" ? r.audio > 0 : r.audio === 0;
      check(!r.err && r.frames > 0 && sound && r.t >= 10, `${name} plays after a seek, ${want === "direct" ? "with" : "without"} sound: ${JSON.stringify(r)}`);
    }
    if (want !== "convert") return;
    const audio = name.endsWith(".ts") || got.video ? "copy" : "aac";
    const video = got.video || "copy";
    check(got.audio === audio, `${name}: sound ${got.audio}`);
    const state = await convert(id, audio, video);
    const c = await play(`/api/video/converted?id=${id}&audio=${audio}&video=${video}`);
    check(state === "ready" && !c.err && c.frames > 0 && c.audio > 0 && c.t >= 10, `${name} converted (${state}) plays after a seek, with sound: ${JSON.stringify(c)}`);
  };
  const names = Object.entries(expected);
  for (let i = 0; i < names.length; i += 3) await Promise.all(names.slice(i, i + 3).map(one));

  // Subtitles: the sidecar and both embedded tracks as WebVTT.
  const anime = series.find((s) => s.title === "Anime Name");
  const a = await api(`/api/video/show?id=${anime.id}`);
  const first = a.seasons[0].episodes[0];
  const subTracks = [...byName["Test.Show.S01E02.mkv"].subs.map((t) => [byName["Test.Show.S01E02.mkv"].id, t]), ...first.subs.map((t) => [first.id, t])];
  for (const [id, t] of subTracks) {
    const text = await page.evaluate((u) => fetch(u).then((r) => r.text()), `/api/video/subs?id=${id}&track=${t.track}`);
    check(text.startsWith("WEBVTT") && text.includes("-->"), `subtitles ${id}/${t.track} (${t.codec}) are WebVTT`);
  }

  // Pictures.
  for (const u of [`/api/video/poster?id=${show.id}`, `/api/video/thumb?id=${eps[0].id}`]) {
    const ct = await page.evaluate((x) => fetch(x).then((r) => r.status + " " + r.headers.get("content-type")), u);
    check(ct === "200 image/jpeg", `${u}: ${ct}`);
  }

  // The page itself, if built: the grid shows both series.
  if (process.env.PAGE !== "0") {
    await page.goto(base + "/");
    await page.waitForSelector("text=Test Show", { timeout: 5000 }).then(
      () => check(true, "the page lists the series"),
      () => check(false, "the page lists the series"),
    );
  }
  check(errors.length === 0, `no page errors ${errors.join("; ")}`);
  await browser.close();
  console.log(failed ? `${failed} failed` : "all passed");
  process.exit(failed ? 1 : 0);
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
