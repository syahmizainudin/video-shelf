// By-hand check of converting in the player: an AC3 episode waits, then plays with sound; the next one is
// converted meanwhile; a copy removed while it plays is made again; and Play without sound still works.
// Usage: node tests/e2e/convert.cjs <port> <data dir>/converted <shot dir>   (start from a fresh database)
const fs = require("fs");
const { chromium } = require(process.env.PLAYWRIGHT || "playwright");
const [port, cache, shots, exe = "/usr/bin/google-chrome"] = process.argv.slice(2);
const base = `http://127.0.0.1:${port}/`;
let failed = 0;
const check = (ok, what) => { console.log(`${ok ? "ok  " : "FAIL"} ${what}`); if (!ok) failed++; };
const copies = () => (fs.existsSync(cache) ? fs.readdirSync(cache).filter((f) => !f.includes(".part.")) : []);

(async () => {
  const browser = await chromium.launch({ executablePath: exe, args: ["--autoplay-policy=no-user-gesture-required"] });
  const page = await browser.newPage({ viewport: { width: 1100, height: 760 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.goto(base);
  const ids = await page.evaluate(async () => {
    const { series } = await (await fetch("api/video/series")).json();
    const d = await (await fetch(`api/video/show?id=${series.find((x) => x.title === "Test Show").id}`)).json();
    return Object.fromEntries(d.seasons.flatMap((x) => x.episodes).map((e) => [e.name.match(/S\d\dE\d\d/)[0], e.id]));
  });
  const sound = () => page.evaluate(() => { const v = document.querySelector("video"); return v ? { t: v.currentTime, src: v.getAttribute("src"), audio: v.webkitAudioDecodedByteCount, frames: v.getVideoPlaybackQuality().totalVideoFrames } : null; });
  const playing = (past) => page.waitForFunction((t) => { const v = document.querySelector("video"); return v && v.currentTime > t; }, past, { timeout: 20000 }).then(() => true, () => false);

  // Hold the server's answer once, to see the waiting screen.
  await page.route("**/api/video/convert", async (route) => {
    await route.fulfill({ json: { state: "running", progress: 0.42 } });
    await page.unroute("**/api/video/convert");
  });
  await page.goto(base + `#/play/${ids.S02E04}`);
  await page.waitForSelector("text=42%");
  await page.screenshot({ path: `${shots}/converting.png` });
  check(await playing(3), "the E-AC3 episode plays when it's converted");
  let v = await sound();
  check(v && v.src.includes("converted") && v.audio > 0 && v.frames > 0, `with sound: ${JSON.stringify(v)}`);
  for (let i = 0; i < 50 && copies().length < 2; i++) await page.waitForTimeout(200);
  check(copies().some((f) => f.startsWith(`${ids.S02E05}-`)), `the next episode (DTS) is converted meanwhile (${copies()})`);

  // The copy goes away (a long pause, room needed): made again, and carries on from the same place.
  await page.evaluate(() => { const v = document.querySelector("video"); v.pause(); v.currentTime = 12; });
  await page.waitForTimeout(500);
  for (const f of copies()) fs.unlinkSync(`${cache}/${f}`);
  await page.evaluate(() => { const v = document.querySelector("video"); v.src = v.getAttribute("src") + "&again"; }); // a new request: 404
  check(await playing(12.5), "a removed copy is made again");
  v = await sound();
  check(v && v.t < 17 && v.audio > 0, `and carries on from the same place: ${JSON.stringify(v)}`);

  await page.route("**/api/video/convert", (r) => r.fulfill({ json: { state: "failed", error: "ffmpeg couldn't convert this file: broken" } }));
  await page.goto(base + `#/play/${ids.S02E06}`);
  check(await page.waitForSelector("text=broken", { timeout: 5000 }).then(() => true, () => false), "a failure says why");
  check((await page.$("text=Play without sound")) === null, "and a file Chrome can't open isn't offered without sound");
  await page.unroute("**/api/video/convert");
  await page.click("text=Try again");
  check(await playing(2), "Try again converts and plays it");

  await page.route("**/api/video/convert", (r) => r.fulfill({ json: { state: "waiting", progress: 0 } }));
  await page.goto(base + `#/play/${ids.S01E03}`);
  await page.click("text=Play without sound now");
  check(await playing(1), "Play without sound plays at once");
  v = await sound();
  check(v && v.src.includes("stream") && v.audio === 0, `from the original: ${JSON.stringify(v)}`);
  check(errors.length === 0, `no page errors ${errors.join("; ")}`);
  await browser.close();
  console.log(failed ? `${failed} failed` : "all passed");
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
