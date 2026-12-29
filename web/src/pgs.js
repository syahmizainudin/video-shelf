// Reads PGS (Blu-ray picture) subtitles: the .sup file ffmpeg copies out of the video. No browser parts, so
// it's tested in Node; pictures.js draws what it finds.
//
// The file is a row of segments. A composition (0x16) starts a "display set" and says what is on screen from
// its time on; palettes (0x14) and objects (0x15, run-length coded pictures) are kept until the next set that
// isn't "normal", which starts afresh. So a set that only changes the palette (a fade) uses the picture sent
// before it, with the newest colours.

const PALETTE = 0x14;
const OBJECT = 0x15;
const COMPOSITION = 0x16;
const MAX_SIDE = 4096; // of a screen or a picture: nothing real is bigger, and a broken file mustn't take the memory

/** Every display set in the file, in order: { time (seconds), width, height, normal, palette, boxes, parts }.
 * A file that breaks off or turns to nonsense gives what came before. */
export function readSets(buffer) {
  const view = new DataView(buffer);
  const sets = [];
  let at = 0;
  while (at + 13 <= view.byteLength && view.getUint16(at) === 0x5047) {
    const type = view.getUint8(at + 10);
    const start = at + 13;
    const end = start + view.getUint16(at + 11);
    if (end > view.byteLength) break;
    if (type === COMPOSITION) {
      const set = composition(view, start, end);
      if (!set) break;
      sets.push({ time: view.getUint32(at + 2) / 90000, ...set, parts: [] });
    } else if ((type === PALETTE || type === OBJECT) && sets.length) {
      sets[sets.length - 1].parts.push({ type, start, end });
    }
    at = end;
  }
  // Matroska files made by some tools have a set or two out of order.
  sets.sort((a, b) => a.time - b.time);
  return { view, sets };
}

function composition(view, start, end) {
  if (end - start < 11) return null;
  const width = view.getUint16(start);
  const height = view.getUint16(start + 2);
  if (!width || !height || width > MAX_SIDE || height > MAX_SIDE) return null;
  const boxes = [];
  let at = start + 11;
  for (let n = view.getUint8(start + 10); n && at + 8 <= end; n--) {
    const box = { object: view.getUint16(at), x: view.getUint16(at + 4), y: view.getUint16(at + 6), crop: null };
    const cropped = view.getUint8(at + 3) & 0x80;
    at += 8;
    if (cropped) {
      if (at + 8 > end) break;
      box.crop = { x: view.getUint16(at), y: view.getUint16(at + 2), w: view.getUint16(at + 4), h: view.getUint16(at + 6) };
      at += 8;
    }
    boxes.push(box);
  }
  return { width, height, normal: (view.getUint8(start + 7) & 0xc0) === 0, palette: view.getUint8(start + 9), boxes };
}

/** Which set is on screen at `time`: its index, or -1 before the first one. */
export function indexAt(sets, time) {
  let low = 0;
  let high = sets.length;
  while (low < high) {
    const mid = (low + high) >> 1;
    if (sets[mid].time <= time) low = mid + 1;
    else high = mid;
  }
  return low - 1;
}

/** The pictures of set `index`: [{ x, y, w, h, crop, pixels }], pixels as RGBA bytes. Empty when it clears. */
export function pictures({ view, sets }, index) {
  const set = sets[index];
  if (!set || !set.boxes.length) return [];
  let first = index;
  while (first > 0 && sets[first].normal) first--;
  const colours = new Map(); // palette id -> 256 RGBA colours
  const objects = new Map(); // object id -> { w, h, pieces }
  for (let i = first; i <= index; i++) {
    for (const p of sets[i].parts) {
      if (p.type === PALETTE) readPalette(view, p, colours, set.height);
      else readObject(view, p, objects);
    }
  }
  const palette = colours.get(set.palette);
  if (!palette) return [];
  const out = [];
  for (const { object, x, y, crop } of set.boxes) {
    const o = objects.get(object);
    if (o) out.push({ x, y, w: o.w, h: o.h, crop, pixels: decode(view, o, palette) });
  }
  return out;
}

function readPalette(view, { start, end }, colours, height) {
  if (end - start < 2) return;
  const id = view.getUint8(start);
  const table = colours.get(id) || new Uint8ClampedArray(1024);
  colours.set(id, table);
  // BT.709 for HD, BT.601 for DVD-sized pictures; 16-235 becomes 0-255.
  const [rv, gu, gv, bu] = height > 576 ? [1.793, 0.213, 0.533, 2.112] : [1.596, 0.392, 0.813, 2.017];
  for (let at = start + 2; at + 5 <= end; at += 5) {
    const i = view.getUint8(at) * 4;
    const y = 1.164 * (view.getUint8(at + 1) - 16);
    const cr = view.getUint8(at + 2) - 128;
    const cb = view.getUint8(at + 3) - 128;
    table[i] = y + rv * cr;
    table[i + 1] = y - gu * cb - gv * cr;
    table[i + 2] = y + bu * cb;
    table[i + 3] = view.getUint8(at + 4);
  }
}

function readObject(view, { start, end }, objects) {
  if (end - start < 4) return;
  const id = view.getUint16(start);
  if (view.getUint8(start + 3) & 0x80) {
    // the first piece also has the picture's size
    objects.delete(id);
    if (end - start < 11) return;
    const w = view.getUint16(start + 7);
    const h = view.getUint16(start + 9);
    if (w && h && w <= MAX_SIDE && h <= MAX_SIDE) objects.set(id, { w, h, pieces: [[start + 11, end]] });
  } else {
    objects.get(id)?.pieces.push([start + 4, end]);
  }
}

function decode(view, { w, h, pieces }, palette) {
  const pixels = new Uint8ClampedArray(w * h * 4);
  let piece = 0;
  let at = pieces[0][0];
  const next = () => {
    while (piece < pieces.length && at >= pieces[piece][1]) at = pieces[++piece]?.[0];
    return piece < pieces.length ? view.getUint8(at++) : -1;
  };
  let x = 0;
  let y = 0;
  while (y < h) {
    let colour = next();
    let run = 1;
    if (colour < 0) break;
    if (colour === 0) {
      const flags = next();
      if (flags < 0) break;
      if (flags === 0) {
        x = 0;
        y++;
        continue;
      }
      run = flags & 0x3f;
      if (flags & 0x40) run = (run << 8) | Math.max(0, next());
      colour = flags & 0x80 ? Math.max(0, next()) : 0;
    }
    const c = colour * 4;
    for (const stop = Math.min(w, x + run); x < stop; x++) {
      const to = (y * w + x) * 4;
      pixels[to] = palette[c];
      pixels[to + 1] = palette[c + 1];
      pixels[to + 2] = palette[c + 2];
      pixels[to + 3] = palette[c + 3];
    }
  }
  return pixels;
}
