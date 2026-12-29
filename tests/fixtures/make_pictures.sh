#!/bin/bash
# A small library for the picture (PGS) subtitle check: a plain blue picture, so every red pixel is a subtitle.
# Each track shows a red box from 1 s (the fade: fully from 2 s) to 18 s. Usage: make_pictures.sh <library dir>
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
S="${1:?library dir}/Picture Show"; mkdir -p "$S"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
ff() { ffmpeg -hide_banner -loglevel error -y "$@"; }
video() { ff -f lavfi -i "color=c=0x000080:size=$1:rate=24:duration=20" -f lavfi -i "sine=duration=20" \
          -c:v libx264 -preset ultrafast -pix_fmt yuv420p -c:a aac "$2"; }
video 1280x720 "$T/v.mkv"; video 1280x536 "$T/wide.mkv"
for k in plain big fade crop; do python3 "$here/../pgs.py" $k "$T/$k.sup"; done
# -copyts: or ffmpeg moves the first subtitle to 0 s
put() { ff -copyts -i "$T/$1.mkv" -i "$T/$2.sup" -map 0 -map 1 -c copy -metadata:s:s:0 language=eng \
        -disposition:s:0 default "${@:4}" "$S/Picture.Show.S01E0$3.mkv"; }
put v plain 1
put v big 2             # made for 1920x1080, over a 1280x720 picture
put v fade 3            # drawn once, then only its colours change
put v crop 4
put v plain 5 -c:a ac3  # and sound to convert
put wide plain 6        # a video cut to a wider shape than its subtitles
