# video-shelf

A library and browser player for your own video series. Point it at a folder of series, browse them by poster, and watch in the browser. Where you stopped, what you've watched and your favourites are kept on the server for each user, so they follow you to any browser.

- **Plays files as they are** where the browser can: it gets the file itself, and seeking works. Tested in Chrome: MP4 and MKV with H.264 (8- and 10-bit) and AAC, FLAC or Opus sound, and WebM with VP9 and Opus. HEVC plays where the computer can decode it in hardware.
- **Asks the browser first.** Before playing, the page checks what this browser can decode. A file it can't play says why ("can't decode HEVC 10-bit video") instead of showing a black picture.
- **Converts what's cheap to convert.** Sound the browser can't play (AC3, E-AC3, DTS, TrueHD) becomes AAC stereo, and a file it can't open (`.ts`, `.avi`) is repackaged. ffmpeg makes an MP4 copy with the picture untouched, and it plays when it's finished: a 24-minute 1080p episode takes a minute or two. The next episode is converted while you watch, and **Play without sound now** skips the wait.
- **Converts the picture when you ask.** For a device that can't decode a file's picture, **Convert it** makes an H.264 copy, up to 720p unless you choose otherwise. That is slow (minutes for a 1080p episode, hours for a film in 4K), so it runs one at a time at low priority and carries on when you leave the page. **Convert season** on the series page does the same for every episode that needs it, one after another. HDR becomes normal colours.
- **Series, seasons and episodes from names.** `Season 1` / `Specials` folders, `S01E02`, `1x02`, dates, and anime numbering (`[Group] Show - 02 [1080p]`). Kodi `.nfo` files win over names.
- **Subtitles** next to a file (`.srt`, `.vtt`, `.ass`, `Show.S01E02.en.srt`) and inside it (SRT, ASS, PGS). **ASS subtitles keep their styles**: fonts attached to the video, colours, positions and effects, drawn by [JASSUB](https://github.com/ThaUnknown/jassub) in the page, offline. Where a browser can't do that, they show as plain text. **Picture subtitles (PGS, from Blu-rays)** are drawn over the video too, without converting it. DVD ones (VobSub) can't be shown.
- **Looks series up online if you want it to** (off by default): plots, genres and posters from AniList and TMDB, below what your own files say.
- **Video folders are only read.** Thumbnails, subtitles, their fonts and converted copies go in video-shelf's own data folder.

It runs on its own; [harbor](https://github.com/syahmizainudin/harbor) mounts it as a Video tab.

## Install

Python 3.10 or newer, and **ffmpeg** (it brings ffprobe):

```bash
sudo apt install ffmpeg
pip install git+https://github.com/syahmizainudin/video-shelf@v0.5.0
```

From a checkout: `pip install --target .deps .`, then run `bin/video-shelf` with `PYTHONPATH=.deps`.

## Use

```bash
video-shelf add /mnt/d/Series    # add a folder of series and scan it
video-shelf ui --open            # the library on http://127.0.0.1:8772/
```

| Command | What it does |
|---|---|
| `ui [-p 8772] [--open] [--no-scan] [--streams 1] [--cache-gb 20] [--picture 720] [--lookup off]` | The library page. Rescans the folders at start-up (in the background) unless `--no-scan`. `--streams`: files converted at once (0: never). `--cache-gb`: space for converted copies; the longest unused go first. `--picture`: the tallest picture made for a device that can't decode a file's own (480, 720, 1080; 0: never). `--lookup`: see below. |
| `add FOLDER` | Add a folder of series and scan it. |
| `scan` | Rescan every folder: new, changed and missing files. |
| `roots` | List the folders. |
| `list` | List the series and their episodes. |

`--db` (or `VIDEO_SHELF_DB`) picks the database; the default is `~/.local/share/video-shelf/video.db`. Thumbnails, subtitles, their fonts and converted copies are kept in `video-shelf-data/` next to it. `--ffmpeg` and `--ffprobe` (or `VIDEO_SHELF_FFMPEG`, `VIDEO_SHELF_FFPROBE`) name the programs to run.

### How a folder is read

```
Series/                              ← a library folder (add this one)
  Some Show/                         ← a series: one folder per series
    tvshow.nfo, poster.jpg           ← optional: title, year, plot, genres; the poster
    Season 01/
      Some.Show.S01E01.Pilot.mkv     ← season 1, episode 1, "Pilot"
      Some.Show.S01E01.en.srt        ← its English subtitles
      Some.Show.S01E01.nfo           ← optional: the episode's title and plot
    Specials/Some.Show.S00E01.mkv    ← season 0, shown as Specials
  [Group] Anime - 01 [1080p].mkv     ← loose files are grouped by show name: "Anime", episode 1
```

- A file nothing numbers is listed at the end of its series, never dropped. `sample` files and folders, and hidden files, are skipped.
- **Pictures:** `poster`, `folder`, `cover` or `show` (`.jpg`, `.png`, `.webp`) in the series folder, else the first episode's thumbnail. An episode's thumbnail is `<name>-thumb.jpg` or `<name>.jpg` next to it, else a frame ffmpeg takes 10% in.
- **ffprobe** reads each new or changed file once (a file is known by its path, size and date). A file it can't read is skipped and counted.
- **Watched** means past 90%. Missing files keep their progress: when they come back, so does it.

### Looking series up online

Off by default. `video-shelf ui --lookup anilist` (anime; no key), `tmdb` (everything else) or `both`. TMDB needs your own **API Read Access Token** (themoviedb.org, Settings, API; not the shorter API key) in the environment variable `VIDEO_SHELF_TMDB_KEY`.

- **What is sent:** a series' title, or an id from its `tvshow.nfo`. Never a path, a user or an address. The page itself asks nobody: the server downloads the posters.
- **What you get:** original title, year, plot, genres and a poster, and from TMDB (in English) episode titles and plots. AniList has no episode plots. It only fills gaps: `.nfo` details and pictures in the folder win, and a series is never renamed.
- **Matching:** a match is taken only when it is clearly the best; a different year or season number, or only an alternative name, rules it out. A year in the folder's name (`Show (2019)`) helps with remakes. Otherwise the series is marked **Needs a match** and you pick from a list on its page. With `both`, files that look like anime (`[Group]` names, Japanese sound) are searched for on AniList first and the rest on TMDB first; if the first has nothing like it, the other one is asked too.
- **Limits:** requests are spaced (AniList allows 30 a minute at the moment, so a big library takes a while), and a service that says wait is left alone for that long. A series is asked about again after 30 days. Details not refreshed for 180 days are dropped, as TMDB's terms want.
- Both services are for non-commercial use; read [AniList's](https://docs.anilist.co/guide/terms-of-use) and [TMDB's](https://www.themoviedb.org/api-terms-of-use) terms.

This product uses TMDB and the TMDB APIs but is not endorsed, certified, or otherwise approved by TMDB. `videoshelf/tmdb.svg` is TMDB's own logo, their trademark, unchanged and used only to say where details come from.

## Security

The page and its API use cbz-webp's guarded server: it listens on 127.0.0.1, checks the `Host` header, and accepts only JSON POSTs from its own origin. Files are found by episode id, never by a path from the request; symlinks that point out of a library folder aren't followed; `.nfo` files with a DOCTYPE or entities are ignored; only JPEG, PNG and WebP pictures are served.

## Develop

See `AGENTS.md`.

## Third-party software

`videoshelf/ass/` holds JASSUB and the libraries compiled into it (libass, FriBidi, FreeType, HarfBuzz, Brotli), under their own licences, LGPL-2.1-or-later among them. [THIRD_PARTY.txt](videoshelf/ass/THIRD_PARTY.txt) has the licences and where the sources are.
