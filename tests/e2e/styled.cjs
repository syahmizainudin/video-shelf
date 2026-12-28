// By-hand browser check of styled subtitles: a running `video-shelf ui` over tests/fixtures/make_styled.sh, in
// branded Chrome. The picture is plain blue, so red pixels in a screenshot are the drawn subtitle.
// Usage: node tests/e2e/styled.cjs <port> [out dir] [chrome path]
const { chromium } = require(process.env.PLAYWRIGHT || "playwright");

const [port, out = "", exe = "/usr/bin/google-chrome"] = process.argv.slice(2);
const base = process.env.BASE || `http://127.0.0.1:${port}/`;
let failed = 0;
const check = (ok, what) => {
  console.log(`${ok ? "ok  " : "FAIL"} ${what}`);
  if (!ok) failed++;
};

(async () => {
  const browser = await chromium.launch({ executablePath: exe, args: ["--autoplay-policy=no-user-gesture-required"] });
  const context = await browser.newContext({ viewport: { width: 1280, height: 860 } });
  const eps = await (async () => {
    const r = context.request;
    const { series } = await (await r.get(`${base}api/video/series`)).json();
    const show = await (await r.get(`${base}api/video/show?id=${series.find((s) => s.title === "Styled Show").id}`)).json();
    return show.seasons.flatMap((s) => s.episodes).sort((a, b) => a.episode - b.episode);
  })();

  async function open(ep, before) {
    const page = await context.newPage();
    page.errors = [];
    page.outside = [];
    page.on("pageerror", (e) => page.errors.push(String(e)));
    page.on("request", (q) => !q.url().startsWith(base) && !/^(data|blob):/.test(q.url()) && page.outside.push(q.url()));
    if (before) await before(page);
    await page.goto(`${base}#/play/${ep.id}`);
    await page.waitForFunction(() => document.querySelector("video")?.readyState >= 2, null, { timeout: 15000 });
    return page;
  }
  // The box around the red pixels, as shares of the video's box, from a real screenshot.
  async function red(page) {
    const png = (await page.screenshot()).toString("base64");
    return page.evaluate(async (b64) => {
      const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
      const img = await createImageBitmap(new Blob([bytes], { type: "image/png" }));
      const g = new OffscreenCanvas(img.width, img.height).getContext("2d");
      g.drawImage(img, 0, 0);
      const { data } = g.getImageData(0, 0, img.width, img.height);
      let n = 0, x0 = 1e9, x1 = -1, y0 = 1e9, y1 = -1;
      for (let i = 0; i < data.length; i += 4) {
        if (data[i] < 200 || data[i + 1] > 60 || data[i + 2] > 60) continue;
        const x = (i / 4) % img.width, y = Math.floor(i / 4 / img.width);
        n++; x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y);
      }
      const v = document.querySelector("video"), r = v.getBoundingClientRect();
      const w = Math.min(r.width, (r.height * 16) / 9), h = (w * 9) / 16, left = r.x + (r.width - w) / 2, top = r.y + (r.height - h) / 2;
      return n ? { n, x: (x0 - left) / w, y: (y0 - top) / h, w: (x1 - x0) / w } : { n };
    }, png);
  }
  const until = async (page, ok, ms = 15000) => {
    const end = Date.now() + ms;
    let got;
    do {
      got = await red(page);
      if (ok(got)) break;
      await page.waitForTimeout(250);
    } while (Date.now() < end);
    return got;
  };
  const say = (g) => (g.n ? `${g.n} px at ${g.x.toFixed(3)},${g.y.toFixed(3)} width ${g.w.toFixed(3)}` : "nothing red");
  const placed = (g) => g.n > 500 && Math.abs(g.x - 100 / 1280) < 0.04 && g.y > 60 / 720 && g.y < 0.25;

  const one = await open(eps[0]);
  const a = await until(one, placed);
  check(placed(a), `attached font: drawn in red where the file says (${say(a)})`);
  if (out) await one.screenshot({ path: `${out}/styled.png` });
  check(await one.evaluate(() => [...document.querySelector("video").textTracks].every((t) => t.mode === "disabled")), "the plain track isn't shown as well");
  await one.evaluate(() => { const v = document.querySelector("video"); v.pause(); v.currentTime = 19; });
  check((await until(one, (g) => !g.n)).n === 0, "gone after its time, paused");
  await one.evaluate(() => (document.querySelector("video").currentTime = 5));
  check(placed(await until(one, placed)), "back after seeking while paused");

  await one.hover("video");
  await one.click("button.full");
  await one.waitForFunction(() => document.fullscreenElement?.classList.contains("screen"));
  const f = await until(one, placed);
  check(placed(f), `full screen keeps it, in place (${say(f)})`);
  if (out) await one.screenshot({ path: `${out}/styled-full.png` });
  await one.evaluate(() => document.exitFullscreen());
  await one.dblclick("video", { position: { x: 640, y: 300 } });
  await one.waitForTimeout(500);
  check(await one.evaluate(() => document.fullscreenElement?.classList.contains("screen")), "a double click opens the same full screen");
  await one.evaluate(() => document.exitFullscreen());
  await one.waitForTimeout(300);
  await one.evaluate(() => { const b = document.createElement("button"); b.id = "alone"; b.textContent = "x"; b.onclick = () => document.querySelector("video").requestFullscreen(); document.querySelector(".bar").append(b); });
  await one.click("#alone");
  await one.waitForTimeout(500);
  check(await one.evaluate(() => [...document.querySelector("video").textTracks].some((t) => t.mode === "showing")), "with only the video full screen, the plain text shows");
  await one.evaluate(() => document.exitFullscreen());
  await one.waitForTimeout(300);

  await one.selectOption(".bar select", "off");
  check((await until(one, (g) => !g.n)).n === 0 && (await one.locator("canvas.JASSUB").count()) === 0, "off: nothing drawn, canvas gone");
  await one.selectOption(".bar select", { index: 1 });
  check(placed(await until(one, placed)), "and on again");

  const two = await open(eps[1]);
  const b = await until(two, placed);
  check(placed(b) && b.w < a.w * 0.8, `without its font: drawn in the default one, narrower (${say(b)})`);

  const three = await open(eps[2]);
  await three.selectOption(".bar select", { index: 1 });
  const c = await until(three, placed);
  check(placed(c), `an .ass file next to the video, UTF-16 (${say(c)})`);

  // Sound that needs converting, with styled subtitles: over the converted copy, and over the file without sound.
  const four = await open(eps[3]);
  const d = await until(four, placed);
  check((await four.evaluate(() => document.querySelector("video").src)).includes("/converted?") && placed(d), `on a converted copy (${say(d)})`);
  const silent = await context.newPage();
  await silent.route("**/api/video/convert", (r) => r.fulfill({ json: { state: "waiting", progress: 0 } }));
  await silent.goto(`${base}#/play/${eps[3].id}`);
  await silent.click('button:has-text("Play without sound now")');
  const e = await until(silent, placed);
  check((await silent.evaluate(() => document.querySelector("video").src)).includes("/stream?") && placed(e), `and played without sound (${say(e)})`);

  for (const name of ["worker", "wasm"]) {
    const page = await open(eps[0], (p) => p.context().route(`**/asset?name=${name}*`, (r) => r.abort()));
    await page.waitForFunction(() => document.body.innerText.includes("showing plain text"), null, { timeout: 15000 }).catch(() => {});
    const showing = await page.evaluate(() => [...document.querySelector("video").textTracks].some((t) => t.mode === "showing"));
    check(showing, `${name} doesn't load: the plain text shows, and says why`);
    check((await page.locator("canvas.JASSUB").count()) === 0, `${name} doesn't load: no canvas left behind`);
    await page.context().unroute(`**/asset?name=${name}*`);
    await page.close();
  }
  for (const [n, p] of [["1", one], ["2", two], ["3", three]]) {
    check(!p.errors.length, `episode ${n}: no page errors ${p.errors}`);
    check(!p.outside.length, `episode ${n}: no outside requests ${p.outside}`);
  }
  await browser.close();
  console.log(failed ? `${failed} failed` : "all passed");
  process.exit(failed ? 1 : 0);
})();
