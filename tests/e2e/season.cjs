// By-hand check of converting a season, in a browser that can't decode HEVC (Linux Chrome): the button, the
// progress, leaving, stopping, and every copy made. Usage: node tests/e2e/season.cjs <port> <shot dir>
// (a fresh database over a library whose only series is a season of HEVC episodes; see README.md)
const { chromium } = require(process.env.PLAYWRIGHT || "playwright");
const [port, shots, exe = "/usr/bin/google-chrome"] = process.argv.slice(2);
const base = `http://127.0.0.1:${port}/`;
let failed = 0;
const check = (ok, what) => { console.log(`${ok ? "ok  " : "FAIL"} ${what}`); if (!ok) failed++; };

(async () => {
  const browser = await chromium.launch({ executablePath: exe, args: ["--autoplay-policy=no-user-gesture-required"] });
  const page = await browser.newPage({ viewport: { width: 390, height: 900 } });
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  await page.goto(base);
  const { id, ids } = await page.evaluate(async () => {
    const { series } = await (await fetch("api/video/series")).json();
    const d = await (await fetch(`api/video/show?id=${series[0].id}`)).json();
    return { id: series[0].id, ids: d.seasons[0].episodes.map((e) => e.id) };
  });
  const states = () => page.evaluate(async (body) => {
    const r = await fetch("api/video/convert-many", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    return Object.values((await r.json()).episodes).map((e) => e.state);
  }, { id, ids, do: "look" });
  const show = base + `#/series/${id}`;
  await page.goto(show);
  await page.waitForSelector("button:has-text('Convert season')");
  await page.screenshot({ path: `${shots}/season-ask.png` });
  check((await states()).every((s) => s === "none"), "opening the page starts nothing");
  await page.click("button:has-text('Convert season')");
  await page.waitForSelector("button:has-text('Stop')");
  await page.waitForFunction(() => /is at \d+%/.test(document.querySelector(".convert").innerText), null, { timeout: 20000 });
  await page.waitForFunction(() => /left for all/.test(document.querySelector(".convert").innerText), null, { timeout: 20000 });
  await page.screenshot({ path: `${shots}/season-running.png` });
  await page.click("button:has-text('Stop')");
  await page.waitForSelector("button:has-text('Convert season')", { timeout: 15000 });
  check(!(await states()).some((s) => s === "running" || s === "waiting"), "Stop empties the queue");
  await page.click("button:has-text('Convert season')");
  await page.waitForSelector("button:has-text('Stop')");
  await page.goto(base); // left
  await page.waitForTimeout(3000);
  check((await states()).some((s) => s === "running"), "it goes on when the page is left");
  await page.goto(show);
  await page.waitForSelector("text=Every episode this device can't play as it is has a converted copy", { timeout: 60000 });
  await page.screenshot({ path: `${shots}/season-ready.png` });
  check((await states()).every((s) => s === "ready"), "every copy is made");
  await page.goto(base + `#/play/${ids[1]}`);
  await page.waitForFunction(() => document.querySelector("video")?.currentTime > 1, null, { timeout: 15000 });
  check(await page.evaluate(() => document.querySelector("video").src.includes("video=h264")), "an episode plays its copy at once");
  check(errors.length === 0, `no page errors ${errors.join("; ")}`);
  await browser.close();
  console.log(failed ? `${failed} failed` : "all passed");
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error("CRASH", e.message); process.exit(2); });
