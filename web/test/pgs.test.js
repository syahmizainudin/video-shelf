// node --test: the PGS reader against small files made here.
import { test } from "node:test";
import assert from "node:assert/strict";
import { indexAt, pictures, readSets } from "../src/pgs.js";

const w16 = (n) => [n >> 8, n & 255];
const seg = (type, time, body) => {
  const t = time * 90000;
  return [0x50, 0x47, (t >>> 24) & 255, (t >>> 16) & 255, (t >>> 8) & 255, t & 255, 0, 0, 0, 0, type, ...w16(body.length), ...body];
};
const compose = (time, state, boxes, { palette = 0, size = [1280, 720] } = {}) =>
  seg(0x16, time, [...w16(size[0]), ...w16(size[1]), 0x10, 0, 0, state, 0, palette, boxes.length, ...boxes.flat()]);
const box = (object, x, y, crop) => [...w16(object), 0, crop ? 0x80 : 0, ...w16(x), ...w16(y), ...(crop || []).flatMap(w16)];
const colours = (time, entries, id = 0) => seg(0x14, time, [id, 0, ...entries.flat()]);
const object = (time, id, w, h, data) => seg(0x15, time, [...w16(id), 0, 0xc0, 0, 0, data.length + 4, ...w16(w), ...w16(h), ...data]);
const end = (time) => seg(0x80, time, []);
const file = (...parts) => readSets(new Uint8Array(parts.flat()).buffer);
const RED = [1, 63, 240, 102, 255];
const START = 0x80;
const LINE = [0, 0x82, 1, 0, 0]; // two pixels of colour 1, end of line
const pixel = (p, x, y) => [...p.pixels.slice((y * p.w + x) * 4, (y * p.w + x) * 4 + 4)];

test("which set is on screen", () => {
  const { sets } = file(compose(1, START, []), compose(2.5, START, []));
  assert.deepEqual([0, 1, 2.4, 2.5, 99].map((t) => indexAt(sets, t)), [-1, 0, 0, 1, 1]);
  assert.equal(indexAt([], 5), -1);
});

test("a picture: colours, runs, transparent gaps and its place", () => {
  // 1 single pixel, 2 transparent (short run), a run of 70 (two-byte length) cut at the picture's edge
  const f = file(compose(1, START, [box(7, 100, 60)]), colours(1, [RED]), object(1, 7, 6, 2, [1, 0, 2, 0, 0xc0, 70, 1, 0, 0, 0, 6, 0, 0]), end(1));
  const [p] = pictures(f, 0);
  assert.deepEqual([p.x, p.y, p.w, p.h, f.sets[0].width], [100, 60, 6, 2, 1280]);
  const [r, g, b, a] = pixel(p, 0, 0);
  assert.ok(r > 250 && g < 5 && b < 5 && a === 255, `${r},${g},${b},${a}`);
  assert.equal(pixel(p, 1, 0)[3], 0);
  assert.equal(pixel(p, 5, 0)[3], 255);
  assert.equal(pixel(p, 0, 1)[3], 0);
});

test("a fade: only the palette changes, and the newest one counts", () => {
  const f = file(
    compose(1, START, [box(1, 0, 0)]), colours(1, [[...RED.slice(0, 4), 0]]), object(1, 1, 2, 1, LINE), end(1),
    compose(2, 0, [box(1, 0, 0)]), colours(2, [[...RED.slice(0, 4), 128]]), end(2),
    compose(3, 0, [box(1, 0, 0)]), colours(3, [RED]), end(3),
  );
  assert.deepEqual([0, 1, 2].map((i) => pixel(pictures(f, i)[0], 0, 0)[3]), [0, 128, 255]);
});

test("a new start forgets what came before; an object sent again replaces the old one", () => {
  const f = file(
    compose(1, START, [box(1, 0, 0)]), colours(1, [RED]), object(1, 1, 2, 1, LINE), end(1),
    compose(2, 0, [box(1, 0, 0)]), object(2, 1, 4, 1, [0, 0x84, 1, 0, 0]), end(2),
    compose(3, START, [box(1, 0, 0)]), end(3),
  );
  assert.deepEqual([0, 1, 2].map((i) => pictures(f, i).map((p) => p.w)), [[2], [4], []]);
});

test("an object in pieces, a crop, and a set that clears", () => {
  const first = seg(0x15, 1, [...w16(1), 0, 0x80, 0, 0, 14, ...w16(2), ...w16(2), 0, 0x82]);
  const last = seg(0x15, 1, [...w16(1), 0, 0x40, 1, 0, 0, ...LINE]);
  const f = file(compose(1, START, [box(1, 5, 5, [1, 0, 1, 2])]), colours(1, [RED]), first, last, end(1), compose(2, START, []), end(2));
  const [p] = pictures(f, 0);
  assert.deepEqual(p.crop, { x: 1, y: 0, w: 1, h: 2 });
  assert.equal(pixel(p, 1, 1)[3], 255);
  assert.deepEqual(pictures(f, 1), []);
  assert.deepEqual(pictures(f, -1), []);
});

test("broken files give what came before, and never throw", () => {
  const good = [compose(1, START, [box(1, 0, 0)]), colours(1, [RED]), object(1, 1, 2, 2, [...LINE, ...LINE]), end(1)].flat();
  for (let n = 0; n < good.length; n++) {
    const f = readSets(new Uint8Array(good.slice(0, n)).buffer);
    pictures(f, 0);
    pictures(f, 5);
  }
  assert.equal(readSets(new TextEncoder().encode("not subtitles at all").buffer).sets.length, 0);
  assert.equal(file(compose(1, START, [box(1, 0, 0)], { size: [65000, 65000] })).sets.length, 0);
  const huge = file(compose(1, START, [box(1, 0, 0)]), colours(1, [RED]), object(1, 1, 60000, 60000, LINE));
  assert.deepEqual(pictures(huge, 0), []);
  const cut = file(compose(1, START, [box(1, 0, 0)]), colours(1, [RED]), object(1, 1, 2, 2, [0]));
  assert.equal(pixel(pictures(cut, 0)[0], 0, 0)[3], 0);
});
