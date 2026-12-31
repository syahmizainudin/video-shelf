# AGENTS.md

Instructions for coding agents working in this repository. Read `README.md` for what it does for its users.

## What this repo is

A library and browser player for your own video series, with progress per user. A public tool; harbor (also public) mounts it as a Video tab, as it does cbz-shelf and rpgm-shelf. The plan, phase by phase, is harbor's `docs/plan-video.md`.

| Path | What it is |
|---|---|
| `videoshelf/library.py` | `Library`: folders (`roots`), series, episodes, progress per `(user, episode)`, favourites per `(user, series)`. Scanning (ffprobe outside the lock), pictures, subtitles as WebVTT. SQLite, migrations in `MIGRATIONS` |
| `videoshelf/convert.py` | `Converter` (`Library.converter`): MP4 copies for files a browser can't play as they are, their jobs and their cache |
| `videoshelf/names.py` | Season and episode numbers, show names and titles from file and folder names |
| `videoshelf/probe.py` | ffprobe: `run_ffprobe`, `summarize` (what is stored), and the RFC 6381 codec strings the page asks the browser about |
| `videoshelf/nfo.py` | Kodi `tvshow.nfo` and episode `.nfo`, read carefully |
| `videoshelf/lookup.py` | The online lookup: `choose` (matching), `Services` (AniList and TMDB, spaced), `Lookup` (`Library.lookup`: the worker, the `lookups` table, what a manager does) |
| `videoshelf/remote.py` | `Remotes` (`Library.remotes`): videos watched while they arrive, for a host that knows where to fetch them |
| `videoshelf/web.py` | `VideoAPI` at `/api/video/` on cbz-webp's console server, `page()` (ui.html with app.js inlined), `serve_video` |
| `videoshelf/ui.html` | The page's static part: styles (harbor's colour tokens) and `#app`. Between the two comments "harbor header" is the CSS of the top of the page (title, count, Folders, then search, sort, ★ Favourites and the page's own filters), the same text in cbz-shelf, rpgm-shelf and video-shelf; harbor's tests compare them, so change all three together. Its markup is `web/src/Head.svelte` and the tools line in `Home.svelte` |
| `videoshelf/app.js` | The page's code, **built** from `web/` and committed. Never edit by hand |
| `web/` | The page's source (Svelte 5, Vite; exact pins, `package-lock.json` committed). `src/playable.js` decides what the browser can play; `test/` runs with `node --test` |
| `videoshelf/ass/` | What draws styled subtitles: JASSUB's worker (**built** from `web/`), its WebAssembly, loader and default font (copied from the npm package), and `THIRD_PARTY.txt` |
| `videoshelf/cli.py` | `video-shelf ui`, `add`, `scan`, `roots`, `list` |
| `tests/` | Unit tests over fake videos (`helpers.video`, `fake_probe`), plus real-ffmpeg tests that skip without it; `tests/fixtures/` builds generated clips; `tests/e2e/` is the by-hand browser check |
| `ci/release_notes.py`, `.github/workflows/` | Release gate, CI and release pipelines, as in the other tools |

The only Python dependency is cbz-webp (pinned by tag): the guarded server (`serve`, with `FileBody` for Range requests), `normalize_path` and `natural_key`. ffmpeg and ffprobe are system programs.

## Never change the user's videos

Library folders are only read: no writes, renames or deletes, and nothing made next to a video. Thumbnails, subtitles, their fonts and converted copies go in `Library.data_dir` (`video-shelf-data/` next to the database), through a temp file and `os.replace`. `clear_cache` only touches that folder.

Removing a folder, or a file going missing, marks it `missing` and keeps its progress and favourites. Never delete user data because a file is gone.

## Files from the request

- **A file is found by its episode id** (`Library.file_of`, `episode`), never by a path or name from a request. Subtitle tracks are named `x<n>` (the n-th file next to the video) and `s<n>` (the n-th embedded track), checked against the episode's own list.
- **Symlinks** that point out of a library folder are not followed during a scan; sidecar files (subtitles, pictures) must resolve inside the video's folder.
- **Pictures** are served only when their first bytes say JPEG, PNG or WebP (`image_type`); SVG and anything else is refused. At most `IMAGE_MAX` bytes.
- **`.nfo`** is XML from other tools: at most `NFO_MAX` bytes, refused if it has a DOCTYPE or an ENTITY, parsed with the standard library only after that check. Keep `test_entities_and_doctypes_are_refused`.
- Server paths (`folder`, `path`) are sent only to users with `video.manage` (`VideoAPI._strip`).

## ffprobe and ffmpeg

- Every run has a timeout (`PROBE_TIMEOUT`, `FFMPEG_TIMEOUT`) and arguments as a list, never a shell. A path goes after `--` (ffprobe) or `-i`.
- A scan probes only new and changed files (path, size, mtime), **outside the database lock**, then writes each folder in one transaction. Scans from the API run in a thread (`VideoAPI._start_scan`); progress is `scan_status`, shown to managers in the state.
- A file ffprobe can't read is counted as `unreadable` and not stored.
- Thumbnails and subtitles are made on request, at most `FFMPEG_AT_ONCE` ffmpeg runs at a time, and each file once (`_making_one`): a season page asks for a dozen thumbnails at once.

## Converted copies (`convert.py`)

- **One finished MP4, not HLS** (decided 2026-12-28): the picture copied, the first sound track copied or made AAC. It is played with Range like any file, so no hls.js, playlist or segments. It is served only when finished (`.part.mp4`, then `os.replace`).
- **The page asks with `POST convert` and keeps asking**: that starts the job, reports it, keeps it alive (`IDLE`) and marks a finished copy as in use (`IN_USE`). It is a POST so the server's Origin check covers it. Only `audio` (`copy` or `aac`), `video` (`copy` or `h264`) and `start` come from the request; everything else in ffmpeg's command comes from the library.
- **Limits:** `streams`, and `guest_streams` for jobs only guests asked for; both and `cache_bytes` may change while running. A job wanted only ahead of time gives way to one somebody waits for.
- **The cache** is kept across restarts and trimmed by last use (the file's mtime). `_make_room` removes nothing unless the new copy will then fit, and never a copy used in the last ten minutes.
- HEVC is tagged `hvc1`: Safari doesn't play `hev1`.
- **A converted picture** (`video=h264`, asked for only when the browser can't decode the file's own) takes minutes and most of the processor, so it differs. Keep these:
  - It starts only when somebody clicks (**Convert it** in the player, **Convert season** on the series page); the page otherwise asks with `start: false`. The next episode's is made ahead only while a converted picture plays.
  - Never started by a guest, who may play a finished copy.
  - One at a time, in its own place, so it never holds up the quick copies; run with `nice`.
  - It goes on when nobody asks any more (phones lock), and then gives way to somebody waiting.
  - **A season** (`POST convert-many`, `keep`/`unkeep`/`pictures`) queues many. They stay queued with nobody asking (`kept_by`), come after anything somebody waits for, and are put back in the queue when they give way. A batch never removes its own copies for room (`batch`): it fails with the reason. Stop takes back only what that user queued. Never for a guest, not even to look; and a guest who opens a queued episode never changes the order. The queue is in memory: a restart empties it, and finished copies stay.
  - Room is reckoned from its bit rate (`HEIGHTS`, `-maxrate`), not from the original's size.
  - One copy a file for every device: `_sound` decides its sound (AAC copied, anything else made AAC), not the browser.
  - 8-bit High profile, at most 1080p, even sides. Chrome plays 10-bit H.264 that phones and TVs refuse, so a browser check doesn't catch a mistake there: `test_pictures_any_browser_plays` does. HDR is tone mapped.
- An error shown to the page must not hold a server path.
- Tests use a stand-in ffmpeg that waits to be told (`ConvertBase`).

## Videos still arriving (`remote.py`)

- **Off unless a host gives it space** (`remote_bytes`) and calls `remotes.add(owner, address)`. Nothing in this repo's own page starts one.
- **The address is a secret.** Never on the item's `repr`, in a message, a print or a command line. urllib's error texts can repeat it, so every message is ours (`test_the_address_never_shows`). ffprobe and ffmpeg only ever read the cache file.
- **Ids are negative and never used twice** (browsers cache by address). `Library.episode` answers for one without asking whose it is, so **`VideoAPI._theirs` checks the owner first, for every action**. A new action is refused for them until it's in `REMOTE_ACTIONS`.
- **One cache file with holes**, one connection, one thread an item. `Remote.have` says what is there. `_next` alone decides what to fetch: what the newest waiting player needs, then what ffprobe reads (`_first`: the start, the end, an MP4's index), then on from the player, then the gaps.
- What needs the whole file goes through `Library._made_from`, which refuses until it's there; converting answers `arriving`.
- A stream of one is `no-store`: an answer cut short must not be cached.
- `_cond` is never held on the network or in ffprobe.

## Picture subtitles (`web/src/pgs.js`, `web/src/pictures.js`)

- A PGS track is copied out as it is (`Library.pictures`, `subs?picture=1`), read by `pgs.js` (no browser parts, tested in Node) and drawn by `pictures.js` on a canvas over the video. There is no text to fall back on.
- **Our own reader, not a package.** libpgs 0.9.0 was tried on 2026-12-29: it uses the first palette of a set instead of the newest, so a subtitle that fades in never shows, and it skips the first subtitle when playback starts inside it. Keep the tests for both.
- A set that isn't "normal" starts afresh; a normal one uses the pictures and colours sent since then. A broken file gives what came before the break and never throws; sizes are capped (`MAX_SIDE`).
- The canvas is fitted into the player's box (`object-fit: contain`): in place for a video of the same shape, and still inside the box for one cut wider.
- The copies are 20-60 MB for a film, so they are capped together (`PICTURES_KEPT`) and served from disk, never read into memory.
- ffmpeg can't write PGS: `tests/pgs.py` makes the files. Mux them with `-copyts`, or the first subtitle moves to 0 s.

## Styled subtitles (`web/src/styled.js`, `videoshelf/ass/`)

- An ASS track is drawn by JASSUB (libass as WebAssembly) on a canvas over the video, from `subs?styled=1` and the video's own fonts. Every other text track, and any ASS track that can't be drawn, is a WebVTT `<track>`. Keep that fallback.
- **Attached fonts are somebody else's files.** They are dumped by number, never by the name in the file, kept only when they start like a font and fit the limits (`FONT_MAX`, `FONTS_MAX`, `FONTS_COUNT`), and stored by content hash, because a season's episodes usually carry the same ones. `font` serves only a hash the episode's own video has. ffmpeg exits with an error after `-dump_attachment` even when it worked, so the files are checked, not the exit code.
- **Assets** are served by name from `web.ASSETS`, never by a path, and only asked for when a styled track is chosen. Their addresses carry a hash of the files (`web.page()`), so a cached worker never meets a new loader.
- **Nothing is fetched from elsewhere:** `queryFonts` stays false, and `web/jassub-stubs.js` leaves out JASSUB's Google Fonts lookup. It also leaves out `rvfc-polyfill`, which is **GPL-3.0**; the build fails if either gets in.
- **Licences:** updating JASSUB means checking its and its dependencies' licences again, and updating `THIRD_PARTY.txt` (texts and source commits). It holds LGPL code (FriBidi), so the `.wasm` stays a separate file that can be replaced.
- The browser's own full screen shows the video without the canvas, so while a track is drawn the player has its own **Full screen** button (`controlslist="nofullscreen"`). With only the video full screen (iPhone, Firefox's button) the plain track shows.
- JASSUB draws on new video frames; a paused video has none, so `drawStyled` asks for the first drawing itself.

## The online lookup (`lookup.py`)

- **Off by default, and only the server asks.** It sends a series' title or an `.nfo` id and nothing else: `test_what_is_sent` checks every request. Never send a path, a user or a host, and never let the page fetch from elsewhere (candidates have no pictures for that reason).
- **A layer, not an edit.** `_store` rewrites `series` and `episodes` from the files on every scan, so what was looked up lives in `lookups` and is merged when read (`Library._series`, `Lookup.fill_episodes`). The files win, and a match never renames a series.
- **Order:** a manager's pick, then an id from the `.nfo`, then the match there was, then a search. `off` (a manager's "Don't look this up") is never asked again by itself. `_keep` and `_mark` check the row again when they write, because a manager may have decided while the worker was asking.
- **Only a clear match is taken** (`CLEAR`, `AHEAD`; `DIFFERENT` caps another year or sequel number). A near miss waits for a manager and isn't sent on to the other service. Adult entries are left out. Two things real answers taught (2026-12-28): a remake's own name has its year in it (`Fruits Basket (2019)`), so a year in brackets is left out of the comparison; and an alternative name can belong to another series (`Demon Slayer` on Onigiri), so `SYNONYM` keeps it below `CLEAR`.
- **The TMDB token** is the API Read Access Token, sent as a bearer header to `TMDB` only: never in an address, a message, the state or the database. Redirects are errors.
- **Their answers are somebody else's data:** size-capped, every field type-checked, descriptions reduced to text. Pictures only from `own_picture` hosts and only when `image_type` knows them. Links are built from the id, never taken from the answer.
- **Their terms:** AniList: 30 requests a minute at the moment, obey `Retry-After`, no mass collection, not for a competing list or tracker service. TMDB: its logo (unmodified) and notice wherever its details show (`Credit.svelte`), nothing kept longer than six months (`KEEP`, `drop_old`).
- **Pauses** (`Paused`) are for the service as a whole: told to wait, refused, unreachable. `LookupFailed` is about one series, which keeps what it had.
- Tests use `tests/standin.py`, written from the services' documentation. Never ask the real ones from a test. Both were tried by hand before 0.4.0 (`tests/try_lookup.py`).

## What the browser can play

Phase 0 found HEVC (no picture) and AC3 (no sound) fail **silently** in browsers that can't decode them. So the page always asks before playing (`web/src/playable.js`): the container with `canPlayType` (Matroska answers "maybe" and plays, while MediaSource says no), the video and the first audio track with `MediaSource.isTypeSupported` and the codec strings from `probe.py`. Never decide by trying to play, and never by a fixed list of codecs: the same HEVC file plays on a Windows computer with HEVC decoding and not on Linux Chrome. MKV is served as `video/x-matroska`, which is what was tested. Keep `tests/e2e/check.cjs`'s verdict table passing.

`playable()` answers `direct`, `convert` (with `audio: copy | aac`, and `silent` when the file itself plays without its sound, which the player offers) with `video: "h264"` when the picture has to be converted, or `no` (not even that copy would play; it says why). `MP4_VIDEO` and `MP4_AUDIO` there match `convert.py`'s.

## Users and permissions (for a host)

`VideoAPI(user_of=, can=, visible=)`:

- `user_of()` is the user id (0 standalone). **None is a guest**: progress, watched and favourite answer 200 with `saved: false` and write nothing.
- `can("video.watch")` gates every GET and the per-user POSTs; `can("video.manage")` gates folders and scans.
- `visible()` gives the library folder ids the user may see, or None for all. Everything outside answers 404, as if it didn't exist.

`/api/state` keys: `video_can` (`watch`, `manage`, and `guest` for a signed-out visitor, whose page hides favourites and watched marks) `video_scan` and `video_lookup` (managers only, else null). The state runs no queries, because harbor polls it every second: folders come from `GET roots` (managers only).

## Database and threads

One SQLite connection (`check_same_thread=False`) behind an `RLock`, WAL, foreign keys on, file mode 0600. Schema changes are new steps in `MIGRATIONS`, never edits to old ones, and never drop user data. One scan at a time (`_scan_lock`).

## The page

Svelte 5, built by Vite into `videoshelf/app.js` (one IIFE, CSS injected) and inlined into `ui.html` by `web.page()`: one file, no CDN, no outside requests, works offline and in dark mode. Colours only through the `:root` tokens (harbor's `docs/design.md`). The colours are one block between two comments, the same text in harbor's `harbor/ui/shell.html` (the original) and every tool's page: change it there and copy it, because harbor's tests compare the copies. `--player` is this page's own, outside the block. URLs are relative (`api/video/...`), so the page works at `/` standalone and at `/video` in harbor. After any change in `web/`, run `npm run build` there and commit `videoshelf/app.js` and `videoshelf/ass/` with the source; CI fails when they differ. New npm packages are exact-pinned devDependencies, build-time only.

## Testing

```bash
pip install --target .deps .
PYTHONPATH=.deps python3 -m unittest discover -s tests    # from the repo root: .deps holds a copy of videoshelf too
ruff check . && ruff format --check .
(cd web && npm ci && npm run build && npm test)
```

- Tests use temp folders and fake videos (`helpers.video`, `fake_probe`). `RealFfmpegTests` makes a two-second clip with ffmpeg and skips without it; CI installs ffmpeg.
- Never point a test at a real video folder or the user's database.
- After changing the player, `playable.js`, `probe.py`'s codec strings or how files are served, run `tests/e2e` by hand (see its README) in branded Chrome.

## Git

Commits use the personal GitHub address: check `git config --local user.email` is `118580962+syahmizainudin@users.noreply.github.com` before committing.

## Releasing

1. Set `__version__` in `videoshelf/__init__.py`.
2. Move the `## Unreleased` notes in `CHANGELOG.md` under a new `## <version>` heading.
3. Commit, push to `main`, wait for CI to pass.
4. `git tag v<version> && git push origin v<version>`. Tag only when the user asks for a release.
