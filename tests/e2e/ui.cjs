// By-hand UI walk-through with screenshots, light and dark: grid → series → player → progress kept →
// Continue watching; the AC3 and HEVC episodes show their notes. Usage: node tests/e2e/ui.cjs <port> <shot dir>
const { chromium } = require(process.env.PLAYWRIGHT || "playwright");
const [port, shots, exe = "/usr/bin/google-chrome"] = process.argv.slice(2);
const base = `http://127.0.0.1:${port}/`;
let failed = 0;
const check = (ok, what) => { console.log(`${ok ? "ok  " : "FAIL"} ${what}`); if (!ok) failed++; };

(async () => {
  const browser = await chromium.launch({ executablePath: exe, args: ["--autoplay-policy=no-user-gesture-required"] });
  for (const scheme of ["light", "dark"]) {
    const page = await browser.newPage({ colorScheme: scheme, viewport: { width: 1100, height: 760 } });
    const errors = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    await page.goto(base);
    await page.waitForSelector(".card");
    await page.screenshot({ path: `${shots}/home-${scheme}.png` });
    await page.click(".card >> text=Test Show");
    await page.waitForSelector(".eps li");
    await page.screenshot({ path: `${shots}/series-${scheme}.png`, fullPage: true });
    if (scheme === "light") {
      const notes = await page.$$eval(".eps li", (ls) => ls.map((l) => l.innerText.replace(/\s+/g, " ")));
      check(notes.some((t) => t.includes("S01E03") && t.includes("AC3 sound")), "S01E03 notes its AC3 sound");
      check(notes.some((t) => t.includes("S01E04") && t.includes("HEVC 10-bit")), "S01E04 notes its HEVC video");
      // Play S01E02 for a few seconds, pick its subtitles, go back: progress is kept.
      await page.click("text=S01E02 · The Second One");
      await page.waitForSelector("video");
      await page.waitForFunction(() => document.querySelector("video").currentTime > 3, null, { timeout: 15000 });
      await page.selectOption(".bar select", { index: 1 });
      await page.waitForTimeout(800);
      const cue = await page.evaluate(() => { const t = [...document.querySelector("video").textTracks].find((x) => x.mode === "showing"); return t && t.cues ? t.cues.length : -1; });
      check(cue > 0, `the chosen subtitles show (${cue} cues)`);
      await page.screenshot({ path: `${shots}/player.png` });
      await page.click(".top a"); // back to the series: pauses and sends progress
      await page.waitForSelector(".eps li");
      await page.goto(base);
      await page.waitForSelector(".cont", { timeout: 5000 }).then(() => check(true, "Continue watching shows the episode"), () => check(false, "Continue watching shows the episode"));
      const cont = await page.$eval(".cont", (e) => e.innerText);
      check(cont.includes("S01E02"), `it is S01E02 (${cont.replace(/\s+/g, " ")})`);
      await page.screenshot({ path: `${shots}/home-continue.png` });
      // The tools line: what is found comes before Continue watching, and Favourites is a pressed button.
      await page.fill(".page-tools input[type=search]", "test");
      check((await page.$(".cont")) === null && (await page.$$(".card")).length > 0, "a search hides Continue watching and shows what it found");
      await page.reload();
      await page.waitForSelector(".card");
      check((await page.$(".cont")) !== null && (await page.inputValue(".page-tools input[type=search]")) === "test", "search text kept from an earlier visit doesn't hide it");
      await page.fill(".page-tools input[type=search]", "");
      await page.click("text=★ Favourites");
      check((await page.getAttribute(".page-tools button", "aria-pressed")) === "true" && (await page.$$(".card")).length === 0, "Favourites stays pressed and filters");
      await page.click("text=★ Favourites");
      // The AC3 episode asks first; the HEVC one says it can't play.
      const ids = await page.evaluate(async () => {
        const { series } = await (await fetch("api/video/series")).json();
        const id = series.find((x) => x.title === "Test Show").id;
        const d = await (await fetch(`api/video/show?id=${id}`)).json();
        const eps = d.seasons.flatMap((x) => x.episodes);
        const by = (n) => eps.find((e) => e.name.includes(n)).id;
        return { series: id, ac3: by("S01E03"), hevc: by("S01E04"), e5: by("S01E05"), next5: by("S02E01") };
      });
      process.env.SERIES_ID = String(ids.series);
      // Held at "waiting": playing S01E02 may have had it converted already.
      await page.route("**/api/video/convert", (r) => r.fulfill({ json: { state: "waiting", progress: 0 } }));
      await page.goto(base + `#/play/${ids.ac3}`);
      const seen = (sel) => page.waitForSelector(sel, { timeout: 8000 }).then(() => true, () => false);
      check(await seen("text=Play without sound"), "the AC3 episode offers Play without sound");
      await page.unroute("**/api/video/convert");
      await page.goto(base + `#/play/${ids.hevc}`);
      check(await seen("text=Convert it"), "the HEVC episode offers to convert it");
      await page.screenshot({ path: `${shots}/player-hevc.png` });
      // At the end of an episode: the next one starts after the countdown...
      const toEnd = async (id) => {
        await page.goto(base + `#/play/${id}`);
        await page.waitForSelector("video");
        await page.waitForFunction(() => document.querySelector("video").readyState >= 1);
        await page.evaluate(() => { const v = document.querySelector("video"); v.currentTime = v.duration - 1; v.play(); });
        return seen("text=Next episode in");
      };
      check(await toEnd(ids.e5), "the countdown shows at the end");
      await page.waitForFunction((h) => location.hash === h, `#/play/${ids.next5}`, { timeout: 13000 }).then(
        () => check(true, "the next episode starts after it"), () => check(false, "the next episode starts after it"));
      // ...and leaving during the countdown stops it.
      await toEnd(ids.e5);
      await page.click(".top a");
      await page.waitForTimeout(11500);
      check(page.url().endsWith(`#/series/${ids.series}`), `leaving during the countdown stays put (${page.url().split("#")[1]})`);
      // Folders dialog.
      await page.goto(base);
      await page.click("text=Folders");
      await page.waitForSelector("dialog[open] .roots li");
      await page.screenshot({ path: `${shots}/folders.png` });
    }
    // Narrow (phone) width.
    await page.setViewportSize({ width: 390, height: 800 });
    await page.goto(base + `#/series/${process.env.SERIES_ID}`);
    await page.waitForSelector(".eps li");
    await page.screenshot({ path: `${shots}/phone-${scheme}.png`, fullPage: true });
    check(errors.length === 0, `${scheme}: no page errors ${errors.join("; ")}`);
    await page.close();
  }
  await browser.close();
  console.log(failed ? `${failed} failed` : "all passed");
  process.exit(failed ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
