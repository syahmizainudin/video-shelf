# Browser checks (by hand)

Playwright's own Chromium has no H.264 or AAC decoder, so these run in **branded Google Chrome** (`/usr/bin/google-chrome`, or pass its path).

```bash
tests/fixtures/make_clips.sh /tmp/vs/clips 20 1280x720      # generated clips: no real video (≈1 min)
tests/fixtures/make_library.sh /tmp/vs/clips /tmp/vs/lib
export VIDEO_SHELF_DB=/tmp/vs/video.db
PYTHONPATH=.deps python3 -m videoshelf add /tmp/vs/lib
PYTHONPATH=.deps python3 -m videoshelf ui -p 18921 --no-scan &
export PLAYWRIGHT=/path/to/node_modules/playwright
node tests/e2e/check.cjs 18921          # API, playability verdicts, playback after a seek, subtitles, pictures
node tests/e2e/convert.cjs 18921 /tmp/vs/video-shelf-data/converted /tmp/vs   # converting in the player
node tests/e2e/picture.cjs 18921 /tmp/vs   # converting the picture (HEVC): the button, leaving, coming back
node tests/e2e/ui.cjs 18921 /tmp/vs     # the page, light and dark, phone width; screenshots in /tmp/vs
```

Converting a season needs a library whose only series is a season of HEVC episodes, 45 seconds or so each:

```bash
D="/tmp/vs/slib/Season Show/Season 1"; mkdir -p "$D"
ffmpeg -f lavfi -i testsrc2=s=1280x720:r=24:d=45 -f lavfi -i sine=d=45 -c:v libx265 -preset ultrafast -pix_fmt yuv420p10le -c:a aac "$D/Season.Show.S01E01.mkv"
cp "$D/Season.Show.S01E01.mkv" "$D/Season.Show.S01E02.mkv"; cp "$D/Season.Show.S01E01.mkv" "$D/Season.Show.S01E03.mkv"
export VIDEO_SHELF_DB=/tmp/vs/season.db
PYTHONPATH=.deps python3 -m videoshelf add /tmp/vs/slib && PYTHONPATH=.deps python3 -m videoshelf ui -p 18925 --no-scan &
node tests/e2e/season.cjs 18925 /tmp/vs
```

Styled subtitles have their own small library (a plain blue picture, so red pixels are the subtitle):

```bash
tests/fixtures/make_styled.sh /tmp/vs/styled && export VIDEO_SHELF_DB=/tmp/vs/styled.db
PYTHONPATH=.deps python3 -m videoshelf add /tmp/vs/styled && PYTHONPATH=.deps python3 -m videoshelf ui -p 18922 --no-scan &
node tests/e2e/styled.cjs 18922 /tmp/vs
```

Picture subtitles the same way, with red boxes made by `tests/pgs.py`:

```bash
tests/fixtures/make_pictures.sh /tmp/vs/pictures && export VIDEO_SHELF_DB=/tmp/vs/pictures.db
PYTHONPATH=.deps python3 -m videoshelf add /tmp/vs/pictures && PYTHONPATH=.deps python3 -m videoshelf ui -p 18924 --no-scan &
node tests/e2e/pictures.cjs 18924 /tmp/vs
```

The online lookup's page runs against a stand-in for AniList and TMDB, never the real ones:

```bash
mkdir -p "/tmp/vs/lk/lib/Harbour Lights" && printf video > "/tmp/vs/lk/lib/Harbour Lights/S01E01.mkv" && printf video > "/tmp/vs/lk/lib/[Grp] Fruits Basket - 01.mkv"
ffmpeg -f lavfi -i color=c=teal:s=400x600 -frames:v 1 /tmp/vs/lk/poster.jpg
PYTHONPATH=.:.deps python3 tests/standin.py /tmp/vs/lk/lib 18923 &
node tests/e2e/lookup.cjs 18923 /tmp/vs
```

Expected on Linux Chrome: every check passes. `check.cjs` expects HEVC to need converting; on a computer that decodes HEVC, run it with `HEVC=1`. Start each `ui.cjs` and `convert.cjs` run from a fresh database: progress from an earlier run changes what Continue watching shows.

`prototype_server.py` and `prototype_checks.cjs` are phase 0's prototype (harbor's `docs/plan-video.md`), kept as they ran: HLS through hls.js and the measurements behind the plan.
