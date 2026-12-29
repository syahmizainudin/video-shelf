"""ffprobe: what a video file holds, and the codec strings a browser is asked about.

The browser decides what it can play (``MediaSource.isTypeSupported``), but only from a codec string
such as ``avc1.640028`` or ``hvc1.2.4.L120.B0``. Those are built here from ffprobe's codec, profile,
level and pixel format, so the page needs no knowledge of codecs. Phase 0 (harbor's
``docs/plan-video.md``) found that HEVC and AC3 fail silently when simply tried, so the page always
asks first.
"""

from __future__ import annotations

import json
import subprocess

PROBE_TIMEOUT = 60  # seconds for one ffprobe run (a file on a slow disk)
STYLED_SUBS = {"ass", "ssa"}  # text with fonts, colours and positions, drawn by JASSUB in the page
PICTURE_SUBS = {"hdmv_pgs_subtitle"}  # pictures (Blu-ray), drawn by the page; DVD ones can't be shown
TEXT_SUBS = {"subrip", "srt", "ass", "ssa", "webvtt", "mov_text", "text"}

# ffprobe's H.264 profile name → profile_idc and constraint byte, as hex for avc1.PPCCLL.
_AVC = {
    "constrained baseline": "42E0",
    "baseline": "4200",
    "main": "4D40",
    "extended": "5800",
    "high": "6400",
    "high 10": "6E00",
    "high 10 intra": "6E10",
    "high 4:2:2": "7A00",
    "high 4:2:2 intra": "7A10",
    "high 4:4:4 predictive": "F400",
    "high 4:4:4 intra": "F410",
}
# HEVC profile name → (general_profile_idc, compatibility flags as hex).
_HEVC = {"main": (1, "6"), "main 10": (2, "4"), "main still picture": (3, "8"), "rext": (4, "10")}


class ProbeError(Exception):
    pass


def run_ffprobe(path: str, ffprobe: str = "ffprobe", timeout: float = PROBE_TIMEOUT) -> dict:
    """ffprobe's JSON for a file. ProbeError when it isn't a video ffprobe can read."""
    cmd = [ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", "--", path]
    try:
        done = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as e:
        raise ProbeError(f"ffprobe took longer than {timeout:.0f} s") from e
    except OSError as e:
        raise ProbeError(f"cannot run {ffprobe}: {e}") from e
    if done.returncode != 0:
        msg = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise ProbeError(msg[-1] if msg else f"ffprobe failed ({done.returncode})")
    try:
        return json.loads(done.stdout)
    except ValueError as e:
        raise ProbeError("ffprobe gave no JSON") from e


def attachment_sizes(path: str, ffprobe: str = "ffprobe") -> list[int]:
    """The size of each file attached to a video (a Matroska's fonts), in the order ffmpeg counts them."""
    streams = run_ffprobe(str(path), ffprobe).get("streams") or []
    return [_int(s.get("extradata_size"), 0) for s in streams if s.get("codec_type") == "attachment"]


def bits_of(stream: dict) -> int:
    raw = stream.get("bits_per_raw_sample")
    if isinstance(raw, str) and raw.isdigit():
        return int(raw)
    pix = str(stream.get("pix_fmt") or "")
    for depth in (12, 10):
        if f"p{depth}" in pix:
            return depth
    return 8


def _int(v, default: int = -1) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def video_codec_string(s: dict) -> str | None:
    """The RFC 6381 codec string for a video stream, or None for a codec browsers don't play."""
    codec = s.get("codec_name")
    profile = str(s.get("profile") or "").lower()
    level = _int(s.get("level"))
    bits = bits_of(s)
    if codec == "h264":
        prof = _AVC.get(profile) or ("6E00" if bits > 8 else "6400")
        return f"avc1.{prof}{(level if 0 < level < 256 else 40):02X}"
    if codec == "hevc":
        idc, compat = _HEVC.get(profile) or ((2, "4") if bits > 8 else (1, "6"))
        return f"hvc1.{idc}.{compat}.L{level if level > 0 else 120}.B0"
    if codec == "vp9":
        p = _int(profile.replace("profile", "").strip(), 2 if bits > 8 else 0)
        return f"vp09.{max(p, 0):02d}.10.{bits:02d}"
    if codec == "av1":
        p = {"main": 0, "high": 1, "professional": 2}.get(profile, 0)
        return f"av01.{p}.08M.{bits:02d}"
    if codec == "vp8":
        return "vp8"
    if codec == "mpeg4":
        return "mp4v.20.9"  # asked anyway: browsers say no, and the page says why
    return None


def audio_codec_string(s: dict) -> str | None:
    codec = s.get("codec_name")
    profile = str(s.get("profile") or "").lower()
    return {
        "aac": "mp4a.40.5" if "he" in profile else "mp4a.40.2",
        "mp3": "mp4a.6B",
        "opus": "opus",
        "flac": "flac",
        "vorbis": "vorbis",
        "ac3": "ac-3",
        "eac3": "ec-3",
        "dts": "dtsc",
        "truehd": "mlpa",
    }.get(codec)


def _tag(s: dict, key: str) -> str:
    v = (s.get("tags") or {}).get(key) or (s.get("tags") or {}).get(key.upper()) or ""
    return str(v)[:80]


def summarize(raw: dict) -> dict:
    """The parts of ffprobe's answer the library keeps (stored as JSON on the episode)."""
    fmt = raw.get("format") or {}
    streams = raw.get("streams") or []
    try:
        duration = float(fmt.get("duration") or 0)
    except ValueError:
        duration = 0.0
    out = {
        "container": str(fmt.get("format_name") or ""),
        "duration": round(duration, 3),
        "video": None,
        "audio": [],
        "subs": [],
    }
    for s in streams:
        kind = s.get("codec_type")
        disp = s.get("disposition") or {}
        if kind == "video" and out["video"] is None and not disp.get("attached_pic"):
            out["video"] = {
                "codec": s.get("codec_name") or "",
                "profile": str(s.get("profile") or ""),
                "width": _int(s.get("width"), 0),
                "height": _int(s.get("height"), 0),
                "bits": bits_of(s),
                "mime": video_codec_string(s),
            }
        elif kind == "audio":
            out["audio"].append(
                {
                    "codec": s.get("codec_name") or "",
                    "channels": _int(s.get("channels"), 0),
                    "lang": _tag(s, "language"),
                    "title": _tag(s, "title"),
                    "default": bool(disp.get("default")),
                    "mime": audio_codec_string(s),
                }
            )
        elif kind == "subtitle":
            codec = s.get("codec_name") or ""
            out["subs"].append(
                {
                    "codec": codec,
                    "lang": _tag(s, "language"),
                    "title": _tag(s, "title"),
                    "default": bool(disp.get("default")),
                    "forced": bool(disp.get("forced")),
                    "text": codec in TEXT_SUBS,
                }
            )
    if out["video"] is None:
        raise ProbeError("no video stream")
    return out


def container_kind(container: str, suffix: str) -> str:
    """``mp4``, ``webm``, ``matroska`` or ``other``: what the page asks ``canPlayType`` about.
    ffprobe names Matroska and WebM together ("matroska,webm"), so the suffix tells them apart."""
    suffix = suffix.lower()
    if "mp4" in container or "mov" in container:
        return "mp4"
    if "matroska" in container or "webm" in container:
        return "webm" if suffix == ".webm" else "matroska"
    return "other"
