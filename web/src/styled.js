// Styled (ASS) subtitles, drawn over the video by JASSUB: libass as WebAssembly in a worker, with the fonts
// attached to the video. Everything comes from this server; fonts are never looked up online or on the
// computer. Where it can't start, the player shows the same track as plain WebVTT.
import JASSUB from "jassub";
import { url, video } from "./api.js";

// Which build of those files this page belongs to (web.page() fills it in), so that after an update the
// browser's cache never mixes two.
const BUILD = document.querySelector("meta[name=assets]")?.content || "";

export function canStyle() {
  return Boolean(
    globalThis.Worker &&
      globalThis.WebAssembly &&
      globalThis.OffscreenCanvas &&
      HTMLVideoElement.prototype.requestVideoFrameCallback,
  );
}

const asset = (name) => url("asset", { name, v: BUILD });

/** Draws `track` over `el`. Resolves to a function that takes it away again; rejects when it can't start.
 * `broke` is called if its worker fails later. */
export async function drawStyled(el, episode, track, left, broke) {
  const { fonts } = await video("fonts", { id: episode }).catch(() => ({ fonts: [] })); // the default font draws it
  if (left()) return () => {};
  const wasmUrl = asset("wasm");
  const wasmWorkerUrl = asset("glue");
  const drawn = new JASSUB({
    video: el,
    subUrl: url("subs", { id: episode, track, styled: 1 }),
    fonts: fonts.map((name) => url("font", { id: episode, name })),
    availableFonts: { "liberation sans": asset("font") },
    queryFonts: false,
    workerUrl: asset("worker"),
    wasmUrl,
    wasmWorkerUrl,
    modernWasmUrl: wasmUrl,
    modernWasmWorkerUrl: wasmWorkerUrl,
  });
  const failed = new Promise((_, no) => {
    drawn._worker.addEventListener("error", (e) => no(new Error(e.message || "its worker didn't load")));
  });
  try {
    await Promise.race([drawn.ready, failed]);
  } catch (e) {
    // destroy() waits for ready, which never comes when the worker didn't load
    drawn._worker.terminate();
    drawn.destroy().catch(() => {});
    throw e;
  }
  drawn._worker.addEventListener("error", () => left() || broke());
  if (el.paused && el.videoWidth) {
    // It draws with each new video frame, and a paused video has none.
    const now = { expectedDisplayTime: performance.now(), width: el.videoWidth, height: el.videoHeight, mediaTime: el.currentTime };
    drawn.manualRender(now, true).catch(console.error);
  }
  return () => drawn.destroy().catch(() => {});
}
