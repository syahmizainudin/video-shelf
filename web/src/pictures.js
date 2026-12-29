// Picture (PGS) subtitles, drawn on a canvas over the video. The canvas has the subtitles' own size and is
// fitted into the player's box like the video, so they keep their place at any size and in full screen, and
// stay inside the box when the video was cut to a wider shape than they were made for.
import { url } from "./api.js";
import { indexAt, pictures, readSets } from "./pgs.js";

/** Draws `track` over `el`. Resolves to a function that takes it away again; rejects when it can't be read. */
export async function drawPictures(el, episode, track, left) {
  const r = await fetch(url("subs", { id: episode, track, picture: 1 }), { credentials: "same-origin" });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `${r.status} ${r.statusText}`);
  const file = readSets(await r.arrayBuffer());
  if (left()) return () => {};
  if (!file.sets.length) throw new Error("there are no pictures in this track");

  const canvas = document.createElement("canvas");
  canvas.className = "pictures";
  canvas.style.cssText = "position:absolute;inset:0;width:100%;height:100%;object-fit:contain;pointer-events:none";
  const g = canvas.getContext("2d");
  el.after(canvas);

  let shown = -1;
  function draw() {
    const i = indexAt(file.sets, el.currentTime);
    if (i === shown) return;
    shown = i;
    const set = file.sets[i];
    if (set && (canvas.width !== set.width || canvas.height !== set.height)) {
      canvas.width = set.width;
      canvas.height = set.height;
    }
    g.clearRect(0, 0, canvas.width, canvas.height);
    for (const { x, y, w, h, crop, pixels } of pictures(file, i)) {
      const picture = new ImageData(pixels, w, h);
      if (crop) g.putImageData(picture, x - crop.x, y - crop.y, crop.x, crop.y, crop.w, crop.h);
      else g.putImageData(picture, x, y);
    }
  }

  // With each video frame where the browser says when; the events cover seeking while paused and the rest.
  let frame = 0;
  const each = () => {
    draw();
    frame = el.requestVideoFrameCallback(each);
  };
  if (el.requestVideoFrameCallback) frame = el.requestVideoFrameCallback(each);
  const events = ["timeupdate", "seeking", "seeked"];
  for (const e of events) el.addEventListener(e, draw);
  draw();
  return () => {
    if (frame) el.cancelVideoFrameCallback(frame);
    for (const e of events) el.removeEventListener(e, draw);
    canvas.remove();
  };
}
