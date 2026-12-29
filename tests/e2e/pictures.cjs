// By-hand browser check of picture (PGS) subtitles: a running `video-shelf ui` over
// tests/fixtures/make_pictures.sh, in branded Chrome. The video is plain blue, so red pixels in a screenshot
// are the drawn subtitle. Usage: node tests/e2e/pictures.cjs <port> [out dir] [chrome path]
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
  const { series } = await (await context.request.get(`${base}api/video/series`)).json();
  const show = await (await context.request.get(`${base}api/video/show?id=${series.find((s) => s.title === "Picture Show").id}`)).json();
  const eps = show.seasons.flatMap((s) => s.episodes).sort((a, b) => a.episode - b.episode);
  const errors = [], outside = [];

  async function open(ep, before) {
    const page = await context.newPage();
    page.on("pageerror", (e) => errors.push(`${ep.name}: ${e}`));
    page.on("request", (q) => !q.url().startsWith(base) && !/^(data|blob):/.test(q.url()) && outside.push(q.url()));
    if (before) await before(page);
    await page.goto(`${base}#/play/${ep.id}`);
    await page.waitForFunction(() => document.querySelector("video")?.readyState >= 2, null, { timeout: 15000 });
    return page;
  }
  const at = (page, t) => page.evaluate((t) => { const v = document.querySelector("video"); v.pause(); v.currentTime = t; }, t);
  // The box around the red pixels, as shares of the picture (the video's shape inside its box).
  async function red(page) {
    const png = (await page.screenshot()).toString("base64");
    return page.evaluate(async (b64) => {
      const img = await createImageBitmap(new Blob([Uint8Array.from(atob(b64), (c) => c.charCodeAt(0))], { type: "image/png" }));
      const g = new OffscreenCanvas(img.width, img.height).getContext("2d");
      g.drawImage(img, 0, 0);
      const { data } = g.getImageData(0, 0, img.width, img.height);
      let n = 0, x0 = 1e9, x1 = -1, y0 = 1e9, y1 = -1;
      for (let i = 0; i < data.length; i += 4) {
        if (data[i] < 200 || data[i + 1] > 60 || data[i + 2] > 60) continue;
        const x = (i / 4) % img.width, y = Math.floor(i / 4 / img.width);
        n++; x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y);
      }
      if (!n) return { n };
      const r = document.querySelector("video").getBoundingClientRect();
      const w = Math.min(r.width, (r.height * 16) / 9), h = (w * 9) / 16, left = r.x + (r.width - w) / 2, top = r.y + (r.height - h) / 2;
      return { n, x: (x0 - left) / w, y: (y0 - top) / h, w: (x1 + 1 - x0) / w, h: (y1 + 1 - y0) / h };
    }, png);
  }
  const until = async (page, ok, ms = 12000) => {
    const end = Date.now() + ms;
    let got;
    do {
      got = await red(page);
      if (ok(got)) break;
      await page.waitForTimeout(200);
    } while (Date.now() < end);
    return got;
  };
  const near = (a, b) => Math.abs(a - b) < 0.01;
  const placed = (h) => (g) => g.n > 500 && near(g.x, 100 / 1280) && near(g.y, 60 / 720) && near(g.w, 400 / 1280) && near(g.h, h / 720);
  const say = (g) => (g.n ? `at ${g.x.toFixed(3)},${g.y.toFixed(3)} size ${g.w.toFixed(3)}x${g.h.toFixed(3)}` : "nothing red");
  const none = (g) => !g.n;

  const one = await open(eps[0]);
  check((await until(one, placed(60))).n > 0, `drawn while playing, where the file says (${say(await red(one))})`);
  check((await one.locator(".bar select option").allInnerTexts()).some((t) => t.includes("pictures")), "the menu says it is pictures");
  if (out) await one.screenshot({ path: `${out}/pictures.png` });
  await at(one, 19);
  check(none(await until(one, none)), "gone after its time, paused");
  await at(one, 5);
  check(placed(60)(await until(one, placed(60))), "back after seeking while paused");
  await at(one, 0.5);
  check(none(await until(one, none)), "not there before its time");
  await at(one, 5);
  await one.hover("video");
  await one.click("button.full");
  await one.waitForFunction(() => document.fullscreenElement?.classList.contains("screen"));
  const f = await until(one, placed(60));
  check(placed(60)(f), `full screen keeps it, in place (${say(f)})`);
  await one.evaluate(() => document.exitFullscreen());
  await one.waitForTimeout(300);
  await one.selectOption(".bar select", "off");
  check(none(await until(one, none)) && (await one.locator("canvas.pictures").count()) === 0, "off: nothing drawn, canvas gone");
  await one.selectOption(".bar select", { index: 1 });
  check(placed(60)(await until(one, placed(60))), "and on again, while paused in the first subtitle");

  for (const [i, h, what] of [[1, 120, "made for a bigger screen, in many pieces"], [2, 60, "a fade"], [3, 60, "a cropped picture"]]) {
    const page = await open(eps[i]);
    await at(page, 5);
    const g = await until(page, placed(h));
    check(placed(h)(g), `${what} (${say(g)})`);
    if (i === 2) {
      await at(page, 1.2);
      check(none(await until(page, none)), "a fade: nothing yet at its start");
    }
    await page.close();
  }

  const five = await open(eps[4]);
  const c = await until(five, placed(60));
  check((await five.evaluate(() => document.querySelector("video").src)).includes("/converted?") && placed(60)(c), `on a converted copy (${say(c)})`);
  await five.close();

  const six = await open(eps[5]);
  await at(six, 5);
  const w = await until(six, (g) => g.n > 500);
  const inside = await six.evaluate(() => { const v = document.querySelector("video").getBoundingClientRect(), p = document.querySelector("canvas.pictures").getBoundingClientRect(); return p.top >= v.top - 1 && p.bottom <= v.bottom + 1; });
  check(w.n > 500 && inside, "a wider video: drawn, and inside its box");
  if (out) await six.screenshot({ path: `${out}/pictures-wide.png` });
  await six.close();

  const bad = await open(eps[0], (p) => p.route("**/api/video/subs*picture=1*", (r) => r.fulfill({ status: 400, json: { error: "broken" } })));
  await bad.waitForFunction(() => document.body.innerText.includes("couldn't be drawn"), null, { timeout: 8000 }).catch(() => {});
  check((await bad.innerText(".bar")).includes("These subtitles couldn't be drawn"), "can't be read: the page says so and plays on");
  check(!errors.length, `no page errors ${errors}`);
  check(!outside.length, `no outside requests ${outside}`);
  await browser.close();
  console.log(failed ? `${failed} failed` : "all passed");
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.log("FAIL", e.message); process.exit(1); });
