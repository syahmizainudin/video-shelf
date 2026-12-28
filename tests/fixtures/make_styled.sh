#!/bin/bash
# A small library for the styled-subtitle check: a plain blue picture, so every red pixel is a subtitle.
# Each video says "iiiiiiii" in red, in DejaVu Sans Mono, at a set place from 1 s to 18 s.
# Usage: make_styled.sh <library dir>
set -euo pipefail
S="${1:?library dir}/Styled Show"; mkdir -p "$S"
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
FONT=/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf
cat > "$T/s.ass" <<'ASS'
[Script Info]
ScriptType: v4.00+
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans Mono,90,&H000000FF,&H000000FF,&H000000FF,&H00000000,0,0,0,0,100,100,0,0,1,2,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:18.00,Default,,0,0,0,,{\pos(100,60)}iiiiiiii
ASS
ff() { ffmpeg -hide_banner -loglevel error -y "$@"; }
ff -f lavfi -i "color=c=0x000080:size=1280x720:rate=24:duration=20" -f lavfi -i "sine=duration=20" \
   -c:v libx264 -preset ultrafast -pix_fmt yuv420p -c:a aac "$T/v.mkv"
sub=(-i "$T/v.mkv" -i "$T/s.ass" -map 0 -map 1 -c copy -metadata:s:s:0 language=eng -disposition:s:0 default)
ff "${sub[@]}" -attach "$FONT" -metadata:s:t mimetype=font/ttf "$S/Styled.Show.S01E01.mkv"  # its font attached
ff "${sub[@]}" "$S/Styled.Show.S01E02.mkv"                                                  # its font missing
ff "${sub[@]}" -c:a ac3 -attach "$FONT" -metadata:s:t mimetype=font/ttf "$S/Styled.Show.S01E04.mkv"  # and sound to convert
cp "$T/v.mkv" "$S/Styled.Show.S01E03.mkv"
iconv -t UTF-16 "$T/s.ass" > "$S/Styled.Show.S01E03.en.ass"                                 # a file next to it, UTF-16
