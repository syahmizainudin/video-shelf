"""Fake videos for the tests: files with made-up bytes and a probe that answers from their names.

Real clips (for the ffmpeg tests and the browser check) come from ``tests/fixtures/make_clips.sh``.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from videoshelf.probe import ProbeError

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32 + b"jpeg-bytes"
HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def summary(name: str, duration: float = 1440.0) -> dict:
    """What probe.summarize would say: HEVC for names with 'hevc', AC3 audio for 'ac3'."""
    hevc, ac3 = "hevc" in name.lower(), "ac3" in name.lower()
    return {
        "container": "matroska,webm" if name.endswith((".mkv", ".webm")) else "mov,mp4,m4a,3gp,3g2,mj2",
        "duration": duration,
        "video": {
            "codec": "hevc" if hevc else "h264",
            "profile": "Main 10" if hevc else "High",
            "width": 1920,
            "height": 1080,
            "bits": 10 if hevc else 8,
            "mime": "hvc1.2.4.L120.B0" if hevc else "avc1.640028",
        },
        "audio": [
            {
                "codec": "ac3" if ac3 else "aac",
                "channels": 2,
                "lang": "jpn",
                "title": "",
                "default": True,
                "mime": "ac-3" if ac3 else "mp4a.40.2",
            }
        ],
        "subs": [
            {"codec": "ass", "lang": "eng", "title": "Full", "default": True, "forced": False, "text": True}
        ],
    }


def fake_probe(path: Path) -> dict:
    data = Path(path).read_bytes()
    if not data.startswith(b"video"):
        raise ProbeError("not a video")
    return summary(Path(path).name)


class CountingProbe:
    def __init__(self):
        self.calls: list[str] = []

    def __call__(self, path):
        self.calls.append(Path(path).name)
        return fake_probe(path)


def video(path: Path, data: bytes = b"video-bytes") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def make_clip(path: Path, seconds: int = 2, extra: list[str] | None = None) -> Path:
    """A real H.264/AAC clip with an SRT track, made by ffmpeg (tests that need one skip without ffmpeg)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    srt = path.with_name("_cue.srt")
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n\n")
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size=320x240:rate=24:duration={seconds}",
        "-f",
        "lavfi",
        "-i",
        f"sine=duration={seconds}",
        "-i",
        str(srt),
        "-map",
        "0",
        "-map",
        "1",
        "-map",
        "2",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-c:s",
        "srt",
        *(extra or []),
        str(path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, timeout=120)
    srt.unlink()
    return path
