// By-hand check of converting the picture, in a browser that can't decode HEVC (Linux Chrome): nothing
// starts by itself, the button does, it goes on when the page is left, and the copy plays.
// Usage: node tests/e2e/picture.cjs <port> <shot dir>   (start from a fresh database)
const { chromium } = require(process.env.PLAYWRIGHT || "playwright");
const [port, shots, exe = "/usr/bin/google-chrome"] = process.argv.slice(2);
const base = `http://127.0.0.1:${port}/`;
let failed = 0;
const check = (ok, what) => { console.log(`${ok ? "ok  " : "FAIL"} ${what}`); if (!ok) failed++; };

(async () => {
  const browser = await chromium.launch({ executablePath: exe, args: ["--autoplay-policy=no-user-gesture-required"] });
  const page = await browser.newPage({ viewport: { width: 390, height: 760 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.goto(base);
  const { id, before, series } = await page.evaluate(async () => {
    const { series } = await (await fetch("api/video/series")).json();
    const s = series.find((x) => x.title === "Test Show").id;
    const d = await (await fetch(`api/video/show?id=${s}`)).json();
    const by = (n) => d.seasons.flatMap((x) => x.episodes).find((e) => e.name.includes(n)).id;
    return { series: s, id: by("S01E04"), before: by("S01E03") };
  });
  const state = () => page.evaluate(async (id) => (await (await fetch("api/video/convert", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id, audio: "copy", video: "h264", start: false }) })).json()).state, id);
  await page.goto(base + `#/play/${before}`); // its sound is converted, and the next one's would be meanwhile
  await page.waitForFunction(() => document.querySelector("video")?.currentTime > 3, null, { timeout: 30000 });
  check((await state()) === "none", "playing the episode before it doesn't start its picture");
  await page.goto(base + `#/series/${series}`);
  await page.waitForSelector("text=so it has to be converted");
  await page.goto(base + `#/play/${id}`);
  await page.waitForSelector("text=Convert it");
  await page.screenshot({ path: `${shots}/picture-ask.png` });
  await page.waitForTimeout(2500);
  check((await state()) === "none", "opening it starts nothing");
  await page.click("text=Convert it");
  await page.waitForSelector("text=You can leave: it goes on");
  await page.screenshot({ path: `${shots}/picture-running.png` });
  await page.goto(base);
  check(["running", "ready"].includes(await state()), "it goes on when the page is left");
  await page.goto(base + `#/play/${id}`);
  await page.waitForFunction(() => document.querySelector("video")?.currentTime > 2, null, { timeout: 60000 });
  const v = await page.evaluate(() => { const v = document.querySelector("video"); return { w: v.videoWidth, h: v.videoHeight, frames: v.getVideoPlaybackQuality().totalVideoFrames, audio: v.webkitAudioDecodedByteCount, src: v.getAttribute("src") }; });
  check(v.w > 0 && v.frames > 0 && v.audio > 0 && v.src.includes("video=h264"), `coming back plays it, with picture and sound: ${JSON.stringify(v)}`);
  await page.screenshot({ path: `${shots}/picture-playing.png` });
  check(errors.length === 0, `no page errors ${errors.join("; ")}`);
  await browser.close();
  console.log(failed ? `${failed} failed` : "all passed");
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error("CRASH", e.message); process.exit(2); });
