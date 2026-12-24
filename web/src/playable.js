// Whether this browser can play an episode as it is, asked before playing: phase 0 (harbor's
// docs/plan-video.md) found HEVC (no picture) and AC3 (no sound) fail silently when simply tried.
//
// The container is asked with canPlayType (both Chromes say "maybe" for Matroska and play it, while
// MediaSource says no). The codecs are asked with MediaSource.isTypeSupported, using MP4-style codec
// strings the server built from ffprobe (probe.py). Chrome plays an MKV's first audio track, so that
// is the one that counts.
//
// Answers: { kind: "direct" } | { kind: "no-sound", reason } | { kind: "no", reason }

const CONTAINERS = { mp4: "video/mp4", webm: "video/webm", matroska: "video/x-matroska" };
const AUDIO_NAMES = { ac3: "AC3", eac3: "E-AC3", dts: "DTS", truehd: "TrueHD", pcm_s16le: "PCM" };

function supported(mime) {
  try {
    return typeof MediaSource !== "undefined" && MediaSource.isTypeSupported(mime);
  } catch {
    return false;
  }
}

function audioMime(codec) {
  return codec === "vorbis" ? 'audio/webm; codecs="vorbis"' : `audio/mp4; codecs="${codec}"`;
}

export function playable(ep, video = document.createElement("video")) {
  const ctype = CONTAINERS[ep.container];
  if (!ctype || video.canPlayType(ctype) === "") {
    return { kind: "no", reason: `this browser can't open ${ep.container === "other" ? "this kind of file" : ep.container} files` };
  }
  const v = ep.video;
  if (!v || !v.mime || !supported(`video/mp4; codecs="${v.mime}"`)) {
    const name = v ? `${v.codec.toUpperCase()}${v.bits > 8 ? ` ${v.bits}-bit` : ""}` : "this";
    return { kind: "no", reason: `this browser can't decode ${name} video` };
  }
  const a = ep.audio && ep.audio[0];
  if (a && (!a.mime || !supported(audioMime(a.mime)))) {
    const name = AUDIO_NAMES[a.codec] || a.codec.toUpperCase();
    return { kind: "no-sound", reason: `this browser can't play ${name} sound` };
  }
  return { kind: "direct" };
}
