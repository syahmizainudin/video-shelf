// node --test: playable() against a fake browser that plays H.264/AAC and Matroska, not HEVC or AC3.
import { test } from "node:test";
import assert from "node:assert/strict";
import { playable } from "../src/playable.js";

const YES = new Set(['video/mp4; codecs="avc1.640028"', 'audio/mp4; codecs="mp4a.40.2"', 'audio/webm; codecs="vorbis"']);
globalThis.MediaSource = { isTypeSupported: (t) => YES.has(t) };
const el = { canPlayType: (t) => (t === "video/x-matroska" ? "maybe" : t === "video/mp4" ? "probably" : "") };
const ep = (o = {}) => ({
  container: "matroska",
  video: { codec: "h264", bits: 8, mime: "avc1.640028" },
  audio: [{ codec: "aac", mime: "mp4a.40.2" }],
  ...o,
});

test("H.264/AAC in Matroska plays directly", () => assert.deepEqual(playable(ep(), el), { kind: "direct" }));
test("HEVC is refused with its name", () => {
  const r = playable(ep({ video: { codec: "hevc", bits: 10, mime: "hvc1.2.4.L120.B0" } }), el);
  assert.equal(r.kind, "no");
  assert.match(r.reason, /HEVC 10-bit/);
});
test("AC3 plays without sound only", () => {
  const r = playable(ep({ audio: [{ codec: "ac3", mime: "ac-3" }] }), el);
  assert.equal(r.kind, "no-sound");
  assert.match(r.reason, /AC3/);
});
test("only the first audio track counts", () => {
  const r = playable(ep({ audio: [{ codec: "ac3", mime: "ac-3" }, { codec: "aac", mime: "mp4a.40.2" }] }), el);
  assert.equal(r.kind, "no-sound");
});
test("no audio at all is fine", () => assert.equal(playable(ep({ audio: [] }), el).kind, "direct"));
test("a container the browser can't open", () => {
  assert.equal(playable(ep({ container: "webm" }), el).kind, "no");
  assert.match(playable(ep({ container: "other" }), el).reason, /this kind of file/);
});
test("a codec with no string", () => assert.equal(playable(ep({ video: { codec: "wmv3", bits: 8, mime: null } }), el).kind, "no"));
test("sound with no codec string (DTS, TrueHD, PCM) never counts as direct", () => {
  for (const codec of ["dts", "truehd", "pcm_s16le"]) {
    const r = playable(ep({ audio: [{ codec, mime: null }] }), el);
    assert.equal(r.kind, "no-sound", codec);
  }
});
