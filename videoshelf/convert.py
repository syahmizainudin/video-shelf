"""Copies a browser can play, for files it can't open or whose sound it can't play.

Mostly the picture isn't touched: ffmpeg copies it into an MP4, with the first audio track copied too
or converted to AAC stereo. The finished MP4 is then streamed like any other file, so seeking is
exact. A 24-minute 1080p episode takes seconds (copy) to a minute or two (sound converted).

**The picture** (``picture="h264"``) is converted only for a browser that can't decode it, such as HEVC
where the device has no decoder. That takes many minutes and most of the processor, so it has its own
rules: at most one at a time, beside the ``streams``, at low priority; started only on purpose
(``start``); never started by a guest; and once running it goes on when nobody asks any more (a phone
locks, a tab is closed), but then gives way to somebody who is waiting. ``picture_height`` is the
tallest picture it makes, and 0 turns it off.

**Many at once** (``keep``): pictures queued for a whole season stay queued with nobody asking, until
they are made or the user who queued them stops them. They are made one after another, after anything
somebody waits for, and never push out copies of their own batch.

**Jobs.** A page asks for a copy and keeps asking until it's ready; those requests are also what keeps
the job alive. A job nobody has asked about for ``IDLE`` seconds is stopped. At most ``streams`` run
at once, and at most ``guest_streams`` that only guests want, which queue behind signed-in users'. A copy
made ahead of time (the next episode) gives way to one somebody is waiting for.

**The cache.** Copies are as big as the originals, so the folder has a size limit: the ones unused for
longest go first, never one that is being watched. Finished copies are kept across restarts; an
unfinished one is a ``.part.mp4``, removed when the converter first runs again.
"""

from __future__ import annotations

import contextlib
import math
import os
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .probe import ProbeError, run_ffprobe

IDLE = 150  # seconds without a request before a job stops; browsers slow a hidden tab to one a minute
KEEP_FAILED = 24 * 3600  # a queued picture that failed is shown this long after nobody asks
IN_USE = 600  # seconds after its last use that a copy is never removed (the player reports every minute)
TICK = 0.5
CACHE_BYTES = 20 * 1024**3
PART = ".part.mp4"
AUDIO = ("copy", "aac")
PICTURE = ("copy", "h264")
# Tallest picture -> the most bits a second its copy may use, which also bounds the copy's size.
HEIGHTS = {480: 2_000_000, 720: 4_000_000, 1080: 8_000_000}
AUDIO_BITS = 192_000
HDR = {"smpte2084", "arib-std-b67"}  # PQ (HDR10) and HLG: grey and flat when shown as normal video
TO_SDR = (
    "zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,"
    "tonemap=mobius:desat=0,zscale=t=bt709:m=bt709:r=tv"
)
MP4_VIDEO = {"h264", "hevc", "vp9", "av1"}  # what ffmpeg puts in an MP4 and some browser plays
MP4_AUDIO = {"aac", "mp3", "opus", "flac", "ac3", "eac3"}


@dataclass
class Job:
    src: Path
    out: Path
    audio: str
    video_codec: str
    channels: int
    duration: float
    size: int  # of the original: about what the copy will take
    guest: bool  # only guests have asked for it
    ahead: bool  # only wanted ahead of time
    created: float
    seen: float
    height: int = 0  # the tallest picture to make; 0: the picture is copied
    hdr: bool | None = None  # None: not looked at yet
    began: float = 0.0
    state: str = "waiting"  # waiting | running | stopping | failed
    progress: float = 0.0
    error: str = ""
    note: str = ""
    kept_by: set = field(default_factory=set)  # the users who queued it with keep()
    batch: float = 0.0  # when that was (time.time())
    failed: float = 0.0  # when it did (time.monotonic())
    requeue: bool = False  # asked for again (or put back) while stopping
    proc: subprocess.Popen | None = field(default=None, repr=False)
    thread: threading.Thread | None = field(default=None, repr=False)

    @property
    def part(self) -> Path:
        return self.out.with_suffix(PART)


def gb(n: float) -> str:
    return f"{n / 1024**3:.1f} GB"


class Converter:
    """``streams``, ``guest_streams`` and ``picture_height`` may be changed while it runs; 0 ``streams``
    turns converting off, 0 ``picture_height`` only converting the picture."""

    def __init__(
        self,
        folder: Path,
        ffmpeg: str = "ffmpeg",
        streams: int = 1,
        guest_streams: int = 1,
        cache_bytes: int = CACHE_BYTES,
        ffprobe: str = "ffprobe",
        picture_height: int = 720,
    ):
        self.folder = Path(folder)
        self.ffmpeg, self.ffprobe = ffmpeg, ffprobe
        self.picture_height = picture_height
        self.streams, self.guest_streams, self.cache_bytes = streams, guest_streams, cache_bytes
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._jobs: dict[Path, Job] = {}
        self._look: Job | None = None  # a picture job whose turn has come, to be looked at for HDR
        self._thread: threading.Thread | None = None
        self._cleaned = False
        self._closed = False

    # ------------------------------------------------------------ requests
    def _out(self, ep: dict, audio: str, picture: str = "copy") -> tuple[Path, os.stat_result]:
        """The copy's file for an episode: a changed original gets a new one. ValueError for a choice
        that can't work, FileNotFoundError when the original is gone."""
        if audio not in AUDIO:
            raise ValueError("audio must be copy or aac")
        if picture not in PICTURE:
            raise ValueError("video must be copy or h264")
        audio = self._sound(ep, audio, picture)
        if picture == "copy" and ep["video"]["codec"] not in MP4_VIDEO:
            raise ValueError(f"{ep['video']['codec']} video can't be copied into an MP4")
        if audio == "copy" and ep["audio"] and ep["audio"][0]["codec"] not in MP4_AUDIO:
            raise ValueError(f"{ep['audio'][0]['codec']} sound can't be copied into an MP4")
        st = Path(ep["path"]).stat()
        # Not the height: a copy made before the setting changed is still a good one, and may be playing.
        kind = audio if picture == "copy" else f"{audio}-{picture}"
        return self.folder / f"{ep['id']}-{st.st_mtime_ns}-{st.st_size}-{kind}.mp4", st

    @staticmethod
    def _sound(ep: dict, audio: str, picture: str) -> str:
        """A converted picture gets one copy that every device plays, whatever sound this browser asked
        for: another whole conversion only for the sound would take as long again."""
        if picture == "copy":
            return audio
        return "copy" if ep["audio"] and ep["audio"][0]["codec"] == "aac" else "aac"

    @staticmethod
    def _use(out: Path) -> bool:
        """Marks a finished copy as used now; False when there is none."""
        try:
            os.utime(out)
        except OSError:
            return False
        return True

    def file_of(self, ep: dict, audio: str, picture: str = "copy") -> Path | None:
        """The finished copy, or None."""
        out, _ = self._out(ep, audio, picture)
        return out if self._use(out) else None

    def request(
        self,
        ep: dict,
        audio: str,
        guest: bool = False,
        ahead: bool = False,
        retry: bool = False,
        picture: str = "copy",
        start: bool = True,
    ) -> dict:
        """Asks for a copy of an episode (``Library.episode``), and says how it's going: ``state`` is
        ``ready``, ``waiting``, ``running`` (with ``progress``, 0 to 1, and for a picture ``left``,
        about how many seconds), ``failed``, ``off``, or ``none``: there is no copy, and without
        ``start`` none is begun."""
        out, st = self._out(ep, audio, picture)
        height = min(self.picture_height, max(HEIGHTS)) if picture != "copy" else 0
        now = time.monotonic()
        with self._lock:
            if self._use(out):
                return {"state": "ready"}
            if self._closed:
                return {"state": "off", "error": "video-shelf is stopping"}
            job = self._jobs.get(out)
            if job and job.state == "failed" and retry:
                del self._jobs[out]
                job = None
            if job is None:
                if self.streams < 1:
                    return {"state": "off", "error": "converting is turned off"}
                if picture != "copy" and not height:
                    return {"state": "off", "error": "converting the picture is turned off"}
                if picture != "copy" and guest:
                    return {"state": "off", "error": "sign in to have its picture converted"}
                if guest and self.guest_streams < 1:
                    return {"state": "off", "error": "sign in to have files converted"}
                if not start:
                    return {"state": "none"}
                job = self._add(ep, out, st.st_size, self._sound(ep, audio, picture), height, guest, ahead)
            if not (guest and job.height):  # a guest only looks: a picture's place isn't theirs to change
                job.seen = now
                job.guest = job.guest and guest
                job.ahead = job.ahead and ahead
            if job.state == "stopping":
                job.requeue = True
            self._start_thread()
            answer = self._answer(job)
        self._wake.set()
        return answer

    def _add(self, ep: dict, out: Path, size: int, audio: str, height: int, guest: bool, ahead: bool) -> Job:
        first = ep["audio"][0] if ep["audio"] else {}
        duration, now = float(ep["duration"] or 0), time.monotonic()
        job = self._jobs[out] = Job(
            src=Path(ep["path"]),
            out=out,
            audio=audio,
            video_codec=ep["video"]["codec"],
            channels=int(first.get("channels") or 0),
            duration=duration,
            size=self._size(height, duration) or size,
            height=height,
            guest=guest,
            ahead=ahead,
            created=now,
            seen=now,
        )
        return job

    @staticmethod
    def _answer(job: Job) -> dict:
        answer = {
            "state": "waiting" if job.state == "stopping" else job.state,
            "progress": round(job.progress, 3),
        }
        if job.height and job.state == "running" and job.progress > 0.02:
            answer["left"] = round((time.monotonic() - job.began) * (1 - job.progress) / job.progress)
        if job.error:
            answer["error"] = job.error
        elif job.note:
            answer["note"] = job.note
        return answer

    # ------------------------------------------------------------ many pictures at once
    @property
    def pictures_on(self) -> bool:
        return self.streams > 0 and self.picture_height > 0 and not self._closed

    def keep(self, eps: list[dict], user) -> None:
        """Queues the pictures of these episodes, in this order, for ``user``. Copies that exist are
        marked as used, and one that failed is tried again."""
        batch, height = time.time(), min(self.picture_height, max(HEIGHTS))
        with self._lock:
            if not self.pictures_on:
                raise ValueError("converting the picture is turned off")
            for ep in eps:
                try:
                    out, st = self._out(ep, "aac", "h264")
                except FileNotFoundError:
                    continue
                if self._use(out):
                    continue
                job = self._jobs.get(out)
                if job and job.state == "failed":
                    job = None
                if job is None:
                    job = self._add(ep, out, st.st_size, self._sound(ep, "aac", "h264"), height, False, True)
                elif job.state == "stopping":
                    job.requeue = True
                job.kept_by.add(user)
                job.batch = batch
            if self._jobs:
                self._start_thread()
        self._wake.set()

    def unkeep(self, eps: list[dict], user) -> None:
        """Takes back what ``user`` queued. One somebody else queued, or is waiting for, goes on."""
        with self._lock:
            for ep in eps:
                with contextlib.suppress(FileNotFoundError):
                    out, _ = self._out(ep, "aac", "h264")
                    job = self._jobs.get(out)
                    if not job or user not in job.kept_by:
                        continue
                    job.kept_by.discard(user)
                    if job.kept_by or not job.ahead:
                        continue
                    if job.state == "running":
                        self._stop(job)
                    elif job.state == "stopping":
                        job.requeue = False
                    else:
                        del self._jobs[out]
        self._wake.set()

    def pictures(self, eps: list[dict], user) -> list[dict]:
        """How the picture of each episode is going, without asking for any: ``request``'s answer, with
        ``mine`` for one that ``user`` queued."""
        answers = []
        with self._lock:
            for ep in eps:
                try:
                    out, _ = self._out(ep, "aac", "h264")
                except FileNotFoundError:
                    answers.append({"state": "failed", "error": "the file is missing"})
                    continue
                job = self._jobs.get(out)
                if job:
                    answers.append(self._answer(job) | {"mine": user in job.kept_by})
                else:
                    answers.append({"state": "ready" if out.exists() else "none"})
        return answers

    @staticmethod
    def _size(height: int, duration: float) -> int:
        """The most a copy with a converted picture can take, from its bit rate; 0 for a copied one,
        which takes about what the original does."""
        if not height:
            return 0
        bits = next(rate for tall, rate in sorted(HEIGHTS.items()) if height <= tall) + AUDIO_BITS
        return int(bits * duration / 8)

    # ------------------------------------------------------------ the scheduler
    def _start_thread(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="video-convert", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        """Runs while there are jobs, and ends when there are none."""
        while True:
            with self._lock:
                if not self._closed:  # nothing may start once close() has stopped the jobs
                    self._tick()
                if not self._jobs or self._closed:
                    self._thread = None
                    return
                look, self._look = self._look, None
            if look:  # ffprobe takes a moment, so not under the lock
                look.hdr = self._is_hdr(str(look.src))
                continue
            self._wake.wait(TICK)
            self._wake.clear()

    def _tick(self) -> None:
        if not self._cleaned:  # parts left by a process that was killed
            self._cleaned = True
            for p in self.folder.glob(f"*{PART}"):
                p.unlink(missing_ok=True)
        now = time.monotonic()
        for out, job in list(self._jobs.items()):
            if job.height and job.state == "running" and not (self.picture_height and self.streams):
                self._stop(job)  # turned off meanwhile
            elif now - job.seen > IDLE:
                if job.kept_by and (job.state != "failed" or now - job.failed < KEEP_FAILED):
                    job.ahead = True  # its turn comes, with nobody asking
                elif job.state == "running" and job.height:
                    job.ahead = True  # finished anyway, unless somebody is waiting for another
                elif job.state == "running":
                    self._stop(job)
                elif job.state in ("waiting", "failed"):
                    del self._jobs[out]
        waiting = sorted(
            (j for j in self._jobs.values() if j.state == "waiting"),
            key=lambda j: (j.ahead, j.guest, j.created),
        )
        full = set()  # copied pictures and converted ones each have their own places
        for job in waiting:
            kind = bool(job.height)
            if kind and not self.picture_height:
                self._fail(job, "converting the picture is turned off")
                continue
            if kind in full:
                continue
            busy = [j for j in self._jobs.values() if j.state in ("running", "stopping")]
            same = [j for j in busy if bool(j.height) == kind]
            if not kind and job.guest and sum(j.guest for j in same) >= self.guest_streams:
                continue
            places = min(self.streams, 1) if kind else self.streams
            if len(same) >= places:
                self._give_way(job, same, places)
                full.add(kind)
                continue
            try:
                ok = self._make_room(job, busy)
            except ValueError as e:
                self._fail(job, str(e))
                continue
            except OSError as e:  # its text would name the folder
                self._fail(job, f"can't use the folder for converted files: {e.strerror or type(e).__name__}")
                continue
            if ok and kind and job.hdr is None:
                self._look = job  # launched by the next tick, at once
                full.add(kind)
            elif ok:
                self._launch(job)

    def _give_way(self, job: Job, busy: list[Job], places: int) -> None:
        """Somebody is waiting: a copy only being made ahead of time goes back in the queue. A guest
        doesn't push out a signed-in user's."""
        if job.ahead or len(busy) > places or any(j.state == "stopping" for j in busy):
            return
        for other in busy:
            if other.ahead and (other.guest or not job.guest):
                self._stop(other, requeue=True)
                return

    def _copies(self) -> list[tuple[float, int, Path]]:
        out = []
        for p in self.folder.glob("*.mp4"):
            if not p.name.endswith(PART):
                with contextlib.suppress(OSError):
                    st = p.stat()
                    out.append((st.st_mtime, st.st_size, p))
        return sorted(out)

    def _make_room(self, job: Job, busy: list[Job]) -> bool:
        """Removes the copies unused for longest until this one fits. Nothing is removed when that
        wouldn't be enough: False then (it waits), or ValueError when it can never fit."""
        if job.size > self.cache_bytes:
            raise ValueError(
                f"the file is {gb(job.size)}, more than the space for converted files "
                f"({gb(self.cache_bytes)})"
            )
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        copies = self._copies()
        coming = sum(j.size for j in busy)
        over = sum(size for _, size, _ in copies) + coming + job.size - self.cache_bytes
        short = coming + job.size - shutil.disk_usage(self.folder).free
        need, gone, freed = max(over, short), [], 0
        if job.kept_by and job.ahead:
            # Its own batch is newer, so it comes last: a season never pushes out its first episodes.
            copies = [c for c in copies if c[0] < job.batch]
            if need > sum(size for _, size, _ in copies):
                raise ValueError(f"the space for converted files ({gb(self.cache_bytes)}) is full")
        for used, size, path in copies:
            if freed >= need:
                break
            if time.time() - used > IN_USE:
                gone.append(path)
                freed += size
        if freed < need:
            if short > freed and not busy:
                raise ValueError(f"not enough free disk space to convert this file ({gb(job.size)})")
            job.note = "waiting for room for converted files"
            return False
        for path in gone:
            path.unlink(missing_ok=True)
        return True

    # ------------------------------------------------------------ one job
    def _is_hdr(self, path: str) -> bool:
        try:
            streams = run_ffprobe(str(path), self.ffprobe).get("streams") or []
        except ProbeError:
            return False  # then ffmpeg says what's wrong with the file
        return any(s.get("codec_type") == "video" and s.get("color_transfer") in HDR for s in streams)

    def _picture(self, job: Job) -> list[str]:
        """H.264 every phone and TV plays: 8 bits (many refuse 10, though Chrome doesn't), High
        profile, no taller than asked and never made bigger, even sides."""
        rate = next(rate for tall, rate in sorted(HEIGHTS.items()) if job.height <= tall)
        # It has to fit a 16:9 box of that height, or the same box upright for an upright video.
        long, short = math.ceil(job.height * 16 / 9), job.height
        fits = f"min(1\\,min({long}/max(iw\\,ih)\\,{short}/min(iw\\,ih)))"
        filters = (
            f"yadif=deint=interlaced,scale=-2:2*max(1\\,trunc({fits}*ih/2+0.01))"  # 0.01: 239.9999 is 240
        )
        if job.hdr:
            filters += f",{TO_SDR}"
        cmd = ["-vf", f"{filters},format=yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-crf", "22"]
        return [*cmd, "-profile:v", "high", "-maxrate", str(rate), "-bufsize", str(rate * 2)]

    def command(self, job: Job) -> list[str]:
        nice = shutil.which("nice") if job.height else None  # playing and everything else go first
        cmd = [*([nice, "-n", "15"] if nice else []), self.ffmpeg]
        cmd += ["-v", "error", "-nostdin", "-y", "-fflags", "+genpts", "-i", str(job.src)]
        # 0:V is the first real picture track (never cover art); 0:a:0? the first sound, if any.
        cmd += ["-map", "0:V:0", "-map", "0:a:0?", "-map_chapters", "-1"]
        cmd += self._picture(job) if job.height else ["-c:v", "copy"]
        if job.video_codec == "hevc" and not job.height:
            cmd += ["-tag:v", "hvc1"]  # the default, hev1, doesn't play in Safari
        if job.audio == "aac":
            cmd += ["-c:a", "aac", "-b:a", str(AUDIO_BITS)]
            if job.channels > 2:
                cmd += ["-ac", "2"]
        else:
            cmd += ["-c:a", "copy"]
        cmd += ["-movflags", "+faststart", "-progress", "pipe:1", "-nostats", "-f", "mp4", str(job.part)]
        return cmd

    def _launch(self, job: Job) -> None:
        errors = tempfile.TemporaryFile()  # closed by _follow
        try:
            job.proc = subprocess.Popen(self.command(job), stdout=subprocess.PIPE, stderr=errors)
        except OSError as e:
            errors.close()
            self._fail(job, f"cannot run {self.ffmpeg}: {e.strerror or e}")
            return
        job.state, job.progress, job.note, job.began = "running", 0.0, "", time.monotonic()
        job.thread = threading.Thread(
            target=self._follow, args=(job, job.proc, errors), name="video-ffmpeg", daemon=True
        )
        job.thread.start()

    def _follow(self, job: Job, proc: subprocess.Popen, errors) -> None:
        with errors, proc.stdout:
            for line in proc.stdout:
                key, _, value = line.partition(b"=")
                if key == b"out_time_us" and job.duration and value.strip().isdigit():
                    job.progress = min(int(value) / 1e6 / job.duration, 0.99)
            code = proc.wait()
            errors.seek(0)
            said = errors.read(100_000).decode("utf-8", "replace").strip().splitlines()
        with self._lock:
            job.proc = job.thread = None
            if job.state != "stopping" and code == 0:
                try:
                    os.replace(job.part, job.out)
                    del self._jobs[job.out]
                except OSError as e:
                    job.part.unlink(missing_ok=True)
                    self._fail(job, f"couldn't keep the converted file: {e.strerror or e}")
            else:
                job.part.unlink(missing_ok=True)
                if job.state != "stopping":
                    # A server path is only for managers, so none goes to the page.
                    why = said[-1] if said else f"error {code}"
                    for path in (job.src, job.part):
                        why = why.replace(str(path), path.name)
                    self._fail(job, f"ffmpeg couldn't convert this file: {why[:300]}")
                elif job.requeue and not self._closed:
                    job.state, job.progress, job.requeue = "waiting", 0.0, False
                else:
                    del self._jobs[job.out]
        self._wake.set()

    @staticmethod
    def _fail(job: Job, why: str) -> None:
        job.state, job.error, job.failed = "failed", why, time.monotonic()

    @staticmethod
    def _stop(job: Job, requeue: bool = False) -> None:
        job.state, job.requeue = "stopping", requeue
        if job.proc:
            job.proc.kill()

    def close(self) -> None:
        """Stops every job and removes the unfinished copies."""
        with self._lock:
            self._closed = True
            threads = [j.thread for j in self._jobs.values() if j.thread]
            for job in self._jobs.values():
                if job.state == "running":
                    self._stop(job)
            if self._thread:
                threads.append(self._thread)
        self._wake.set()
        for t in threads:
            t.join(10)
