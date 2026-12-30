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
test("HEVC is refused with its name where no copy would play either", () => {
  const r = playable(ep({ video: { codec: "hevc", bits: 10, mime: "hvc1.2.4.L120.B0" } }), el);
  assert.equal(r.kind, "no");
  assert.match(r.reason, /HEVC 10-bit/);
});
test("AC3 gets its sound converted, or plays without it", () => {
  const r = playable(ep({ audio: [{ codec: "ac3", mime: "ac-3" }] }), el);
  assert.equal(r.kind, "convert");
  assert.equal(r.audio, "aac");
  assert.equal(r.silent, true);
  assert.match(r.reason, /AC3/);
});
test("only the first audio track counts", () => {
  const r = playable(ep({ audio: [{ codec: "ac3", mime: "ac-3" }, { codec: "aac", mime: "mp4a.40.2" }] }), el);
  assert.equal(r.kind, "convert");
});
test("no audio at all is fine", () => assert.equal(playable(ep({ audio: [] }), el).kind, "direct"));
test("a container the browser can't open is repackaged", () => {
  const r = playable(ep({ container: "webm" }), el);
  assert.deepEqual([r.kind, r.audio, r.silent], ["convert", "copy", false]);
  assert.match(r.reason, /can't open webm files/);
  assert.match(playable(ep({ container: "other" }), el).reason, /this kind of file/);
});
test("sound that plays but doesn't go in an MP4 is converted with the container", () => {
  const r = playable(ep({ container: "other", audio: [{ codec: "vorbis", mime: "vorbis" }] }), el);
  assert.deepEqual([r.kind, r.audio, r.silent], ["convert", "aac", false]);
});
test("no sound to convert is a copy", () => assert.equal(playable(ep({ container: "other", audio: [] }), el).audio, "copy"));
test("a picture the browser can't decode can be converted, whatever the container or codec", () => {
  YES.add('video/mp4; codecs="avc1.64002A"');
  const hevc = { codec: "hevc", bits: 10, mime: "hvc1.2.4.L120.B0" };
  for (const [video, container] of [[hevc, "matroska"], [hevc, "other"], [{ codec: "mpeg2video", bits: 8, mime: null }, "other"]]) {
    const r = playable(ep({ container, video }), el);
    assert.deepEqual([r.kind, r.video, r.audio, r.silent], ["convert", "h264", "copy", false]);
  }
  assert.match(playable(ep({ video: hevc }), el).reason, /HEVC 10-bit/);
  assert.equal(playable(ep({ video: hevc, audio: [{ codec: "ac3", mime: "ac-3" }] }), el).audio, "aac");
  YES.delete('video/mp4; codecs="avc1.64002A"');
});
test("a codec that doesn't go in an MP4 isn't offered", () => {
  YES.add('video/mp4; codecs="vp8"');
  assert.equal(playable(ep({ container: "other", video: { codec: "vp8", bits: 8, mime: "vp8" } }), el).kind, "no");
});
test("a codec with no string", () => assert.equal(playable(ep({ video: { codec: "wmv3", bits: 8, mime: null } }), el).kind, "no"));
test("sound with no codec string (DTS, TrueHD, PCM) never counts as direct", () => {
  for (const codec of ["dts", "truehd", "pcm_s16le"]) {
    const r = playable(ep({ audio: [{ codec, mime: null }] }), el);
    assert.equal(r.kind, "convert", codec);
  }
});
