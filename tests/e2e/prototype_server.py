"""Phase 0 prototype: video served by cbz-webp's shared server, as harbor would serve it.

GET /api/video/file?name=      the file itself (FileBody, Range)
GET /api/video/probe?name=     ffprobe's streams
GET /api/video/hls?name=&mode= starts an ffmpeg remux (mode copy|audio|full) and serves the playlist
GET /api/video/seg?name=&mode=&f=  one segment (FileBody)
GET /api/video/vtt?name=&track=    a subtitle track as WebVTT (track: srt|ass file, or s:N embedded)
"""

import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from cbzwebp.web import FileBody, serve

HERE = Path(__file__).parent
CLIPS = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE / "clips"
CACHE = HERE / "hls"
HLS_JS = (HERE / "npm/package/dist/hls.min.js").read_text()
MODES = {
    "copy": ["-c:v", "copy", "-c:a", "copy"],
    "audio": ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ac", "2"],
    "full": [
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "21",
        "-pix_fmt",
        "yuv420p",
        "-g",
        "48",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ac",
        "2",
    ],
}
JOBS: dict[tuple, dict] = {}
LOCK = threading.Lock()
LOG = []  # (time, action, range) for the test to read


def clip(name: str) -> Path:
    p = (CLIPS / name).resolve()
    if p.parent != CLIPS.resolve() or not p.is_file():
        raise KeyError("no such clip")
    return p


def start_hls(name: str, mode: str) -> dict:
    key = (name, mode)
    with LOCK:
        if key in JOBS:
            return JOBS[key]
        out = CACHE / f"{name}.{mode}"
        out.mkdir(parents=True, exist_ok=True)
        for f in out.iterdir():
            f.unlink()
        cmd = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(clip(name)),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            *MODES[mode],
            "-f",
            "hls",
            "-hls_time",
            "4",
            "-hls_playlist_type",
            "event",
            "-hls_segment_type",
            "fmp4",
            "-hls_flags",
            "independent_segments",
            "-hls_fmp4_init_filename",
            "init.mp4",
            "-hls_segment_filename",
            str(out / "seg%05d.m4s"),
            str(out / "index.m3u8"),
        ]
        job = {"dir": out, "started": time.time(), "proc": subprocess.Popen(cmd), "first": None}
        JOBS[key] = job
        return job


class VideoAPI:
    def state(self):
        return {}

    def get(self, action, q):
        LOG.append((time.time(), action, q.get("name"), q.get("f")))
        if action == "file":
            p = clip(q["name"])
            ctype = {".mp4": "video/mp4", ".webm": "video/webm"}.get(p.suffix, "video/x-matroska")
            return 200, {"Content-Type": ctype}, FileBody(p)
        if action == "probe":
            out = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_streams",
                    "-show_format",
                    "-of",
                    "json",
                    str(clip(q["name"])),
                ],
                capture_output=True,
                check=True,
            ).stdout
            return 200, {"Content-Type": "application/json"}, out
        if action == "hls":
            job = start_hls(q["name"], q.get("mode", "copy"))
            pl = job["dir"] / "index.m3u8"
            for _ in range(300):  # wait for the first segment, up to 30 s
                if pl.exists() and "#EXTINF" in pl.read_text():
                    break
                time.sleep(0.1)
            if job["first"] is None:
                job["first"] = time.time() - job["started"]
            base = f"seg?name={q['name']}&mode={q.get('mode', 'copy')}&f="
            text = pl.read_text()
            text = re.sub(r'URI="([^"]+)"', lambda m: f'URI="{base}{m.group(1)}"', text)
            text = "\n".join(base + ln if ln and not ln.startswith("#") else ln for ln in text.splitlines())
            return 200, {"Content-Type": "application/vnd.apple.mpegurl"}, text.encode()
        if action == "seg":
            job = JOBS[(q["name"], q.get("mode", "copy"))]
            f = q["f"]
            if not re.fullmatch(r"(init\.mp4|seg\d{5}\.m4s)", f):
                raise ValueError("bad segment")
            ctype = "video/mp4" if f.endswith(".mp4") else "video/iso.segment"
            return 200, {"Content-Type": ctype}, FileBody(job["dir"] / f)
        if action == "vtt":
            track = q["track"]
            if track.startswith("s:"):
                src, extra = clip(q["name"]), ["-map", f"0:{track}"]
            else:
                src, extra = clip(track), []
            out = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", str(src), *extra, "-f", "webvtt", "-"],
                capture_output=True,
                check=True,
            ).stdout
            return 200, {"Content-Type": "text/vtt; charset=utf-8"}, out
        if action == "jobs":
            info = {
                f"{k[0]}.{k[1]}": {"first_segment_s": v["first"], "done": v["proc"].poll() is not None}
                for k, v in JOBS.items()
            }
            return 200, {"Content-Type": "application/json"}, json.dumps(info).encode()
        if action == "log":
            return 200, {"Content-Type": "application/json"}, json.dumps(LOG).encode()
        raise KeyError(action)


CHECK = """<!doctype html><meta charset=utf-8><title>video check</title>
<style>body{font:14px system-ui;margin:20px}td,th{border:1px solid #ccc;padding:4px 8px}table{border-collapse:collapse}</style>
<h1>What this browser plays</h1><p id=ua></p><table id=t><tr><th>Type<th>canPlayType<th>MediaSource</table>
<h2>Direct play of each clip</h2><p>Click Run, wait about 10 seconds. "frames" above 0 means the picture really decodes.</p>
<button id=run>Run</button><table id=r><tr><th>Clip<th>Size<th>Frames after 2 s<th>Audio bytes decoded<th>Result</table>
<video id=v playsinline width=480></video>
<script>
document.getElementById('ua').textContent = navigator.userAgent;
const T = {'H.264/AAC':'video/mp4; codecs="avc1.640028, mp4a.40.2"','H.264 10-bit':'video/mp4; codecs="avc1.6E0028"',
 'HEVC 8-bit':'video/mp4; codecs="hvc1.1.6.L120.90"','HEVC 10-bit':'video/mp4; codecs="hvc1.2.4.L120.90"',
 'AC3':'audio/mp4; codecs="ac-3"','E-AC3':'audio/mp4; codecs="ec-3"','Matroska':'video/x-matroska','VP9/Opus':'video/webm; codecs="vp9, opus"','AV1':'video/mp4; codecs="av01.0.08M.08"'};
const v = document.getElementById('v');
for (const [k,t] of Object.entries(T)) document.getElementById('t').insertAdjacentHTML('beforeend',
  `<tr><td>${k}<td>${v.canPlayType(t)||'no'}<td>${window.MediaSource?MediaSource.isTypeSupported(t):'-'}`);
document.getElementById('run').onclick = async () => {
  for (const n of ['h264_aac.mp4','h264_aac.mkv','h264_ac3.mkv','h264hi10_aac.mkv','hevc10_aac.mkv','vp9_opus.webm']) {
    const row = await new Promise((ok) => {
      v.onerror = () => ok([n,'-','-','-','error '+(v.error&&v.error.code)]);
      v.onloadedmetadata = () => v.play().then(() => setTimeout(() =>
        ok([n, v.videoWidth+'x'+v.videoHeight, v.getVideoPlaybackQuality().totalVideoFrames, v.webkitAudioDecodedByteCount, 'loaded']), 2000), e => ok([n,'-','-','-',String(e)]));
      v.src = '/api/video/file?name=' + n; setTimeout(() => ok([n,'-','-','-','timeout']), 8000);
    });
    document.getElementById('r').insertAdjacentHTML('beforeend', '<tr>' + row.map(c => `<td>${c}`).join(''));
  }
};
</script>"""

PAGE = f"""<!doctype html><meta charset=utf-8><title>video proto</title>
<video id=v controls muted playsinline width=640 crossorigin></video>
<script>{HLS_JS}</script>
<script>
window.playFile = (name) => new Promise((ok, bad) => {{
  const v = document.getElementById('v'); v.src = '/api/video/file?name=' + name;
  v.onloadedmetadata = () => ok({{w: v.videoWidth, h: v.videoHeight, d: v.duration}});
  v.onerror = () => bad(v.error ? v.error.code + ' ' + v.error.message : 'error');
}});
window.playHls = (name, mode) => new Promise((ok, bad) => {{
  const v = document.getElementById('v'); const h = new Hls(); window.hls = h;
  const t0 = performance.now();
  h.on(Hls.Events.ERROR, (e, d) => {{ if (d.fatal) bad(d.type + ' ' + d.details); }});
  v.onloadeddata = () => ok({{w: v.videoWidth, h: v.videoHeight, ms: Math.round(performance.now() - t0)}});
  h.loadSource('/api/video/hls?name=' + name + '&mode=' + mode); h.attachMedia(v);
}});
</script>"""

if __name__ == "__main__":
    port = int(sys.argv[1])
    srv = serve(port, PAGE.encode(), {"/api/video/": VideoAPI()}, pages={"/check": CHECK.encode()})
    print(f"proto on 127.0.0.1:{port}", flush=True)
    try:
        srv.serve_forever()
    finally:
        for j in JOBS.values():
            j["proc"].kill()
