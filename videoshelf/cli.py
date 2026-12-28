"""Command line: ``video-shelf ui``, ``add``, ``scan``, ``roots`` and ``list``."""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import sys
import webbrowser

from . import __version__
from .library import Library, default_db


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="video-shelf", description="A library and browser player for your own video series."
    )
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    ap.add_argument(
        "--db",
        default=os.environ.get("VIDEO_SHELF_DB") or str(default_db()),
        help="library database (default $VIDEO_SHELF_DB or ~/.local/share/video-shelf/video.db)",
    )
    ap.add_argument(
        "--ffmpeg", default=os.environ.get("VIDEO_SHELF_FFMPEG") or "ffmpeg", help="ffmpeg to run"
    )
    ap.add_argument(
        "--ffprobe", default=os.environ.get("VIDEO_SHELF_FFPROBE") or "ffprobe", help="ffprobe to run"
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("ui", help="start the video library in your browser")
    u.add_argument("-p", "--port", type=int, default=8772, help="page port on 127.0.0.1 (default 8772)")
    u.add_argument("--open", action="store_true", help="open it in a browser")
    u.add_argument("--no-scan", action="store_true", help="don't rescan the folders at start-up")
    u.add_argument(
        "--streams", type=int, default=1, help="most files converted at the same time (default 1; 0: never)"
    )
    u.add_argument(
        "--cache-gb", type=float, default=20, help="most space converted files may take, in GB (default 20)"
    )
    a = sub.add_parser("add", help="add a folder of series and scan it")
    a.add_argument("folder")
    sub.add_parser("scan", help="rescan every folder for new, changed and missing videos")
    sub.add_parser("roots", help="list the library folders")
    sub.add_parser("list", help="list the series and their episodes")
    return ap


def _counts(c: dict) -> str:
    extra = f", {c['unreadable']} unreadable" if c.get("unreadable") else ""
    return f"{c['added']} added, {c['updated']} updated, {c['missing']} missing{extra}."


def missing_tools(args) -> list[str]:
    return [t for t in (args.ffprobe, args.ffmpeg) if shutil.which(t) is None]


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd in ("ui", "add", "scan") and missing_tools(args):
        print(
            f"video-shelf: needs {' and '.join(missing_tools(args))} "
            "(install ffmpeg, e.g. sudo apt install ffmpeg)",
            file=sys.stderr,
        )
        return 2
    try:
        lib = Library(args.db, ffmpeg=args.ffmpeg, ffprobe=args.ffprobe)
    except OSError as e:
        print(f"video-shelf: cannot open {args.db}: {e}", file=sys.stderr)
        return 2
    try:
        if args.cmd == "ui":
            return cmd_ui(lib, args)
        if args.cmd == "add":
            root = lib.add_root(args.folder)
            print(f"Added {root['path']}: {root['series']} series, {root['episodes']} episode(s).")
            if lib.scan_status["last"] and lib.scan_status["last"].get("unreadable"):
                print(f"{lib.scan_status['last']['unreadable']} file(s) ffprobe couldn't read were skipped.")
        elif args.cmd == "scan":
            print(_counts(lib.scan()))
        elif args.cmd == "roots":
            roots = lib.roots()
            for r in roots:
                print(f"{r['path']}  ({r['series']} series, {r['episodes']} episodes)")
            if not roots:
                print("No folders yet: video-shelf add <folder>")
        elif args.cmd == "list":
            series = lib.series_list()
            for s in series:
                print(f"{s['title']}  ({s['episodes']} episodes)")
                for e in lib.episodes_of(s["id"]):
                    num = _number(e)
                    print(f"  {num:10} {e['title'] or e['name']}")
            print(f"{len(series)} series.")
    except (ValueError, OSError) as e:
        print(f"video-shelf: {e}", file=sys.stderr)
        return 2
    finally:
        lib.close()
    return 0


def _number(e: dict) -> str:
    if e["season"] is not None and e["episode"] is not None:
        end = f"-E{e['episode_end']:02d}" if e["episode_end"] else ""
        return f"S{e['season']:02d}E{e['episode']:02d}{end}"
    if e["episode"] is not None:
        return f"{e['episode']}"
    return e["air_date"] or "-"


def cmd_ui(lib: Library, args) -> int:
    from .web import serve_video

    lib.converter.streams = max(args.streams, 0)
    lib.converter.cache_bytes = int(max(args.cache_gb, 0) * 1024**3)
    try:
        server, api = serve_video(args.port, lib)
    except OSError as e:
        print(f"video-shelf: cannot listen on 127.0.0.1:{args.port}: {e}", file=sys.stderr)
        return 2
    url = f"http://127.0.0.1:{args.port}/"
    print(f"video-shelf: {url}  (Ctrl+C to stop)", flush=True)
    if not args.no_scan and lib.roots():
        api._start_scan()

    def stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping…", flush=True)
    finally:
        server.server_close()
    return 0
