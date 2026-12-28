# Changelog

Each release has a `## <version>` section. The release pipeline publishes that section as the GitHub release notes, and refuses to release a version without one.

## 0.1.0

- **First release:** a library of your own video series, played in the browser.
  - Library folders hold series. Seasons come from `Season 1` / `Specials` folders or the `S01E02` in names; anime numbering (`[Group] Show - 02`) and dates work too. Loose files are grouped by show name.
  - Kodi `.nfo` files are read for titles and plots. Posters come from the series folder, thumbnails from next to the file or a frame ffmpeg takes.
  - ffprobe reads each new or changed file once. The page asks the browser what it can play before playing, because HEVC and AC3 fail silently in browsers that can't decode them.
  - Files play directly with seeking (Range requests). Subtitles next to the file and inside it (SRT, ASS) are shown as WebVTT.
  - Progress, watched and favourites are kept per user, with Continue watching and a next-episode prompt.
  - `VideoAPI(user_of=, can=, visible=)` for a host such as harbor: `video.watch`, `video.manage`, folder visibility, and guests whose progress isn't saved.
  - Commands: `video-shelf ui`, `add`, `scan`, `roots`, `list`.
- **For a host (harbor):** `/api/state` runs no queries: the folder list moved to `GET roots` (managers only). `video_can.guest` tells the page a signed-out visitor is watching, and it hides favourites and watched marks. A 401 (an expired session) sends the page to the host's `/login`.
- `Library.root_ids()` and `roots(counts=False)`: the folders without counts, for a host's `visible` and polled state.
- Closing the library stops a running scan at its next file. Adding one new file (a finished download) no longer resets the scan progress shown in the Folders dialog.
