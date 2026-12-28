"""Copies a browser can play, for files it can't open or whose sound it can't play.

The picture is never re-encoded: ffmpeg copies it into an MP4, with the first audio track copied too
or converted to AAC stereo. The finished MP4 is then streamed like any other file, so seeking is
exact. A 24-minute 1080p episode takes seconds (copy) to a minute or two (sound converted).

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
import os
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

IDLE = 150  # seconds without a request before a job stops; browsers slow a hidden tab to one a minute
IN_USE = 600  # seconds after its last use that a copy is never removed (the player reports every minute)
TICK = 0.5
CACHE_BYTES = 20 * 1024**3
PART = ".part.mp4"
AUDIO = ("copy", "aac")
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
    state: str = "waiting"  # waiting | running | stopping | failed
    progress: float = 0.0
    error: str = ""
    note: str = ""
    requeue: bool = False  # asked for again (or put back) while stopping
    proc: subprocess.Popen | None = field(default=None, repr=False)
    thread: threading.Thread | None = field(default=None, repr=False)

    @property
    def part(self) -> Path:
        return self.out.with_suffix(PART)


def gb(n: float) -> str:
    return f"{n / 1024**3:.1f} GB"


class Converter:
    """``streams`` and ``guest_streams`` may be changed while it runs; 0 turns converting off."""

    def __init__(
        self,
        folder: Path,
        ffmpeg: str = "ffmpeg",
        streams: int = 1,
        guest_streams: int = 1,
        cache_bytes: int = CACHE_BYTES,
    ):
        self.folder = Path(folder)
        self.ffmpeg = ffmpeg
        self.streams, self.guest_streams, self.cache_bytes = streams, guest_streams, cache_bytes
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._jobs: dict[Path, Job] = {}
        self._thread: threading.Thread | None = None
        self._cleaned = False
        self._closed = False

    # ------------------------------------------------------------ requests
    def _out(self, ep: dict, audio: str) -> tuple[Path, os.stat_result]:
        """The copy's file for an episode: a changed original gets a new one. ValueError for a choice
        that can't work, FileNotFoundError when the original is gone."""
        if audio not in AUDIO:
            raise ValueError("audio must be copy or aac")
        if ep["video"]["codec"] not in MP4_VIDEO:
            raise ValueError(f"{ep['video']['codec']} video can't be copied into an MP4")
        if audio == "copy" and ep["audio"] and ep["audio"][0]["codec"] not in MP4_AUDIO:
            raise ValueError(f"{ep['audio'][0]['codec']} sound can't be copied into an MP4")
        st = Path(ep["path"]).stat()
        return self.folder / f"{ep['id']}-{st.st_mtime_ns}-{st.st_size}-{audio}.mp4", st

    @staticmethod
    def _use(out: Path) -> bool:
        """Marks a finished copy as used now; False when there is none."""
        try:
            os.utime(out)
        except OSError:
            return False
        return True

    def file_of(self, ep: dict, audio: str) -> Path | None:
        """The finished copy, or None."""
        out, _ = self._out(ep, audio)
        return out if self._use(out) else None

    def request(
        self, ep: dict, audio: str, guest: bool = False, ahead: bool = False, retry: bool = False
    ) -> dict:
        """Asks for a copy of an episode (``Library.episode``), and says how it's going: ``state`` is
        ``ready``, ``waiting``, ``running`` (with ``progress``, 0 to 1), ``failed`` or ``off``."""
        out, st = self._out(ep, audio)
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
                if guest and self.guest_streams < 1:
                    return {"state": "off", "error": "sign in to have files converted"}
                first = ep["audio"][0] if ep["audio"] else {}
                job = self._jobs[out] = Job(
                    src=Path(ep["path"]),
                    out=out,
                    audio=audio,
                    video_codec=ep["video"]["codec"],
                    channels=int(first.get("channels") or 0),
                    duration=float(ep["duration"] or 0),
                    size=st.st_size,
                    guest=guest,
                    ahead=ahead,
                    created=now,
                    seen=now,
                )
            job.seen = now
            job.guest = job.guest and guest
            job.ahead = job.ahead and ahead
            if job.state == "stopping":
                job.requeue = True
            self._start_thread()
            answer = {
                "state": "waiting" if job.state == "stopping" else job.state,
                "progress": round(job.progress, 3),
            }
            if job.error:
                answer["error"] = job.error
            elif job.note:
                answer["note"] = job.note
        self._wake.set()
        return answer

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
            self._wake.wait(TICK)
            self._wake.clear()

    def _tick(self) -> None:
        if not self._cleaned:  # parts left by a process that was killed
            self._cleaned = True
            for p in self.folder.glob(f"*{PART}"):
                p.unlink(missing_ok=True)
        now = time.monotonic()
        for out, job in list(self._jobs.items()):
            if now - job.seen > IDLE:
                if job.state == "running":
                    self._stop(job)
                elif job.state in ("waiting", "failed"):
                    del self._jobs[out]
        waiting = sorted(
            (j for j in self._jobs.values() if j.state == "waiting"),
            key=lambda j: (j.ahead, j.guest, j.created),
        )
        for job in waiting:
            busy = [j for j in self._jobs.values() if j.state in ("running", "stopping")]
            if job.guest and sum(j.guest for j in busy) >= self.guest_streams:
                continue
            if len(busy) >= self.streams:
                self._give_way(job, busy)
                return
            try:
                ok = self._make_room(job, busy)
            except ValueError as e:
                self._fail(job, str(e))
                continue
            except OSError as e:  # its text would name the folder
                self._fail(job, f"can't use the folder for converted files: {e.strerror or type(e).__name__}")
                continue
            if ok:
                self._launch(job)

    def _give_way(self, job: Job, busy: list[Job]) -> None:
        """Somebody is waiting: a copy only being made ahead of time goes back in the queue. A guest
        doesn't push out a signed-in user's."""
        if job.ahead or len(busy) > self.streams or any(j.state == "stopping" for j in busy):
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
    def command(self, job: Job) -> list[str]:
        cmd = [self.ffmpeg, "-v", "error", "-nostdin", "-y", "-fflags", "+genpts", "-i", str(job.src)]
        # 0:V is the first real picture track (never cover art); 0:a:0? the first sound, if any.
        cmd += ["-map", "0:V:0", "-map", "0:a:0?", "-map_chapters", "-1", "-c:v", "copy"]
        if job.video_codec == "hevc":
            cmd += ["-tag:v", "hvc1"]  # the default, hev1, doesn't play in Safari
        if job.audio == "aac":
            cmd += ["-c:a", "aac", "-b:a", "192k"]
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
        job.state, job.progress, job.note = "running", 0.0, ""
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
        job.state, job.error = "failed", why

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
