#!/bin/bash
# A small library from the generated clips (make_clips.sh): two series in folders, loose anime files.
# Usage: make_library.sh <clips dir> <library dir>
set -euo pipefail
C=${1:?clips}; L=${2:?library}
S="$L/Test Show"; mkdir -p "$S/Season 01" "$S/Season 02" "$S/Specials"
cp "$C/h264_aac.mp4"     "$S/Season 01/Test.Show.S01E01.Pilot.720p.WEB.mp4"
cp "$C/h264_aac.mkv"     "$S/Season 01/Test.Show.S01E02.mkv"
cp "$C/subs.srt"         "$S/Season 01/Test.Show.S01E02.en.srt"
cp "$C/h264_ac3.mkv"     "$S/Season 01/Test.Show.S01E03.mkv"
cp "$C/hevc10_aac.mkv"   "$S/Season 01/Test.Show.S01E04.mkv"
cp "$C/h264hi10_aac.mkv" "$S/Season 01/Test.Show.S01E05.mkv"
cp "$C/vp9_opus.webm"    "$S/Season 02/Test.Show.S02E01.webm"
cp "$C/h264_flac.mkv"    "$S/Season 02/Test.Show.S02E02.mkv"
cp "$C/h264_opus.mkv"    "$S/Season 02/Test.Show.S02E03.mkv"
cp "$C/h264_eac3.mkv"    "$S/Season 02/Test.Show.S02E04.mkv"
cp "$C/h264_dts.mkv"     "$S/Season 02/Test.Show.S02E05.mkv"
ffmpeg -v error -y -i "$C/h264_aac.mp4" -c copy "$S/Season 02/Test.Show.S02E06.ts"  # a container Chrome can't open
cp "$C/h264_aac.mp4"     "$S/Specials/Test.Show.S00E01.Behind.mp4"
cat > "$S/tvshow.nfo" <<'NFO'
<?xml version="1.0" encoding="UTF-8"?>
<tvshow><title>Test Show</title><year>2024</year><plot>A show made of test patterns.</plot><genre>Test</genre></tvshow>
NFO
cat > "$S/Season 01/Test.Show.S01E02.nfo" <<'NFO'
<episodedetails><title>The Second One</title><season>1</season><episode>2</episode><plot>Bars again.</plot></episodedetails>
NFO
cp "$C/h264_subs.mkv"    "$L/[Group] Anime Name - 01 [720p].mkv"
cp "$C/h264_aac.mkv"     "$L/[Group] Anime Name - 02 [720p].mkv"
echo "not a video" >     "$L/[Group] Anime Name - 03 [720p].mkv"
