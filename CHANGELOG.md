# Changelog

Each release has a `## <version>` section. The release pipeline publishes that section as the GitHub release notes, and refuses to release a version without one.

## Unreleased

- **The top of the page is the same as in harbor's Library and Games tabs:** the title with the number of series and episodes beside it and **Folders** on the right, then search, sort and **★ Favourites**, in the same place and size.
- Search and filters are above Continue watching instead of below it, and Continue watching steps aside while you search or look at what needs a match.
- **★ Favourites** and **Needs a match** are buttons that stay pressed instead of tick boxes.

## 0.8.1

- **New colours**, the same as harbor's: navy text on a cool grey, a deeper blue for buttons and links, and a dark theme in the same blues. Text has a contrast of at least 4.5:1 in both, hint text inside fields included.
- Links are in the page's blue instead of the browser's.
- Pins cbz-webp 0.5.3 (was 0.5.2), so it installs beside the other tools in harbor. Only its page's colours changed.

## 0.8.0

- **For hosts: videos watched while they arrive** (`Library(remote_bytes=)`, `library.remotes`). The host says where a file is; it plays from a cache file that is filled where the player needs it, with one Range connection. Subtitles inside it and converted copies come once it is whole. Off by default; standalone nothing changes. Pins cbz-webp 0.5.2, which it needs (`FileBody.open`).

## 0.7.0

- **Convert season** on the series page: on a device that can't decode a season's picture, it converts every episode that needs it, one after another. It shows how far it is and about how long is left, and goes on when you leave. **Stop** drops what you queued; finished copies stay. An episode somebody opens goes first.
- A season never removes its own copies to make room: when the space for converted files is full, it stops and says so. Restarting empties the queue; press the button again for the rest.
- Fixed: a guest opening an episode could push out a picture conversion that was only being made ahead of time.
- **For a host:** `POST convert-many` takes `id` (the series), `ids` (its episodes) and `do` (`start`, `stop` or `look`); 401 for a guest.

## 0.6.0

- **The picture can be converted** for a device that can't decode it, such as HEVC on many phones, TVs and Linux browsers. **Convert it** in the player makes an H.264 copy, up to 720p (`--picture`: 480, 720, 1080, or 0 for never). It takes minutes for a 1080p episode and can take hours for a film in 4K; it carries on when you leave the page and shows about how long is left. The next episode is converted while you watch a converted one.
- One picture is converted at a time, at low priority, without holding up the quick sound conversions. HDR becomes normal colours.
- **For a host:** `Library(picture_height=)` and `converter.picture_height`; `POST convert` takes `video` (`copy` or `h264`) and `start` (`false` only asks), and may answer `none` and `left`; `GET converted` takes `video`. A guest can't start a picture.

## 0.5.0

- **Picture subtitles (PGS, from Blu-rays) can be shown.** The page draws them over the video in their own place and colours, fades included; nothing is converted. The first time a track is chosen, ffmpeg reads through the whole video to copy it out, which takes a while for a big file on a slow disk. The copies are kept in the data folder, at most 1 GB of them.
- When no text track fits, a picture track marked as forced or default is now picked by itself.
- Full screen works as for styled subtitles: the player's own button keeps them; the browser's own full screen of the video alone (iPhone) can't show them.
- **For a host:** no new requests: `GET subs` takes `picture=1`, and a track in `episode` has `picture`.

## 0.4.0

- **Look series up online, off by default** (`ui --lookup anilist|tmdb|both`): plots, genres, years, original titles and posters from [AniList](https://anilist.co) (anime) and [TMDB](https://www.themoviedb.org), and from TMDB also episode titles and plots. Only the server asks, and it sends a series' title or an id from its `.nfo`, nothing else. TMDB needs your own API Read Access Token, in `VIDEO_SHELF_TMDB_KEY`.
- What the files say always wins: `.nfo` details, a poster in the folder, and the series' title, which is never changed. An id in `tvshow.nfo` (TMDB, AniList, TVDB, IMDb) is used instead of a search.
- **Only a clear match is taken.** Otherwise the series says **Needs a match**, and whoever manages the library picks one, or turns the lookup off for that series.
- Details are asked for again after 30 days, and dropped when nobody refreshed them for 180.
- A year in a folder's name (`Show (2019)`) is shown and used for matching.
- **For a host:** `Library(lookup=, tmdb_key=)`; `POST lookup-search`, `lookup-set`, `lookup-clear`, `lookup-refresh` under `video.manage`; the state key `video_lookup` (managers only). No new GETs. `Library.lookup.kick()` starts it when no scan runs at start-up.

## 0.3.0

- **ASS subtitles keep their styles:** fonts attached to the video, colours, positions and effects, drawn over the picture by [JASSUB](https://github.com/ThaUnknown/jassub) 2.5.38. It works offline and looks up no fonts online. Where it can't start, the track shows as plain text, as before.
- While a styled track is on, the player has its own **Full screen** button, because the browser's would leave the subtitles behind.
- The package is about 2.3 MB bigger (`videoshelf/ass/`, loaded only when a styled track is chosen), and holds software under other licences, LGPL-2.1-or-later among them: see `videoshelf/ass/THIRD_PARTY.txt`.
- **For a host:** three new GETs under `video.watch`: `fonts`, `font` and `asset`; `subs` takes `styled=1`. A host that lists what signed-out visitors may ask for needs to add them.

## 0.2.0

- **Sound the browser can't play is converted** (AC3, E-AC3, DTS, TrueHD to AAC stereo), and a file it can't open (`.ts`, `.avi`) is repackaged. ffmpeg makes an MP4 copy with the picture untouched; the player shows its progress and starts when it's done. **Play without sound now** skips the wait.
- The next episode is converted while you watch, and gives way when somebody is waiting for another one.
- Copies are kept in the data folder's `converted/`, up to 20 GB (`ui --cache-gb`); the longest unused go first, never one being watched. One conversion runs at a time (`ui --streams`).
- **For a host:** `Library(streams=, guest_streams=, cache_bytes=)`, also changeable on `Library.converter`; `POST convert` and `GET converted`, both under `video.watch`. `Library.close()` stops conversions.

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
