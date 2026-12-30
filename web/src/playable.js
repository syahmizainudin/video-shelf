// Whether this browser can play an episode as it is, asked before playing: phase 0 (harbor's
// docs/plan-video.md) found HEVC (no picture) and AC3 (no sound) fail silently when simply tried.
//
// The container is asked with canPlayType (both Chromes say "maybe" for Matroska and play it, while
// MediaSource says no). The codecs are asked with MediaSource.isTypeSupported, using MP4-style codec
// strings the server built from ffprobe (probe.py). Chrome plays an MKV's first audio track, so that
// is the one that counts.
//
// Answers: { kind: "direct" }
//        | { kind: "convert", audio: "copy" | "aac", silent, reason }  the server makes an MP4 this
//          browser plays: the picture copied, the sound copied or turned into AAC. silent: the file
//          itself plays, without its sound.
//        | { kind: "convert", video: "h264", audio, silent: false, reason }  the picture has to be
//          converted, which takes minutes: only when somebody asks for it
//        | { kind: "no", reason }  not even a converted copy would play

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

// What ffmpeg can copy into an MP4 (videoshelf/convert.py: MP4_VIDEO, MP4_AUDIO).
const MP4_VIDEO = ["h264", "hevc", "vp9", "av1"];
const MP4_AUDIO = ["aac", "mp3", "opus", "flac", "ac3", "eac3"];

// What a copy with a converted picture is (convert.py: _picture): H.264 High, 8 bits, level 4.2 at most.
const COPY = 'video/mp4; codecs="avc1.64002A"';

export function playable(ep, video = document.createElement("video")) {
  const ctype = CONTAINERS[ep.container];
  const opens = !!ctype && video.canPlayType(ctype) !== "";
  const v = ep.video;
  const a = ep.audio && ep.audio[0];
  const hears = !a || (!!a.mime && supported(audioMime(a.mime)));
  if (!v || !v.mime || !supported(`video/mp4; codecs="${v.mime}"`)) {
    const name = v ? `${v.codec.toUpperCase()}${v.bits > 8 ? ` ${v.bits}-bit` : ""}` : "this";
    const reason = `this browser can't decode ${name} video`;
    if (!v || !supported(COPY) || !supported('audio/mp4; codecs="mp4a.40.2"')) return { kind: "no", reason };
    return { kind: "convert", video: "h264", audio: hears && (!a || MP4_AUDIO.includes(a.codec)) ? "copy" : "aac", silent: false, reason };
  }
  if (opens && hears) return { kind: "direct" };
  const reason = opens
    ? `this browser can't play ${AUDIO_NAMES[a.codec] || a.codec.toUpperCase()} sound`
    : `this browser can't open ${ep.container === "other" ? "this kind of file" : `${ep.container} files`}`;
  const audio = hears && (!a || MP4_AUDIO.includes(a.codec)) ? "copy" : "aac";
  if (!MP4_VIDEO.includes(v.codec) || !supported('audio/mp4; codecs="mp4a.40.2"')) {
    return { kind: "no", reason };
  }
  return { kind: "convert", audio, silent: opens, reason };
}
