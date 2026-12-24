#!/bin/bash
# Generated test clips: a moving test pattern with a burnt-in clock and a sine tone. No real video.
set -euo pipefail
OUT=${1:?out dir}; DUR=${2:-20}; SIZE=${3:-1280x720}
mkdir -p "$OUT"; cd "$OUT"
FONT=/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf
V="testsrc2=size=$SIZE:rate=24:duration=$DUR,drawtext=fontfile=$FONT:text='%{pts\\:hms}':fontsize=48:x=20:y=20:fontcolor=white:box=1:boxcolor=black"
A="sine=frequency=440:duration=$DUR:sample_rate=48000"
ff() { ffmpeg -hide_banner -loglevel error -y "$@"; }

# Subtitles: SRT and ASS, one cue every 4 s.
: > subs.srt
for i in $(seq 0 $((DUR / 4 - 1))); do
  s=$((i * 4)); e=$((s + 3))
  printf '%d\n00:00:%02d,000 --> 00:00:%02d,000\nLine %d at %ds\n\n' $((i + 1)) $s $e $((i + 1)) $s >> subs.srt
done
cat > subs.ass <<EOF
[Script Info]
ScriptType: v4.00+
PlayResX: 1280
PlayResY: 720

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans Mono,48,&H0000FFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,30,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
EOF
for i in $(seq 0 $((DUR / 4 - 1))); do
  s=$((i * 4)); e=$((s + 3))
  printf 'Dialogue: 0,0:00:%02d.00,0:00:%02d.00,Default,,0,0,0,,{\\i1}Styled %d{\\i0} at %ds\n' $s $e $((i + 1)) $s >> subs.ass
done

X264="-c:v libx264 -preset veryfast -g 48 -pix_fmt yuv420p"
# 1. Direct play: MP4 H.264/AAC, moov at the front.
ff -f lavfi -i "$V" -f lavfi -i "$A" $X264 -c:a aac -b:a 128k -movflags +faststart h264_aac.mp4
# 2. Remux: MKV H.264/AAC.
ff -f lavfi -i "$V" -f lavfi -i "$A" $X264 -c:a aac -b:a 128k h264_aac.mkv
# 3. Audio transcode: MKV H.264/AC3.
ff -f lavfi -i "$V" -f lavfi -i "$A" $X264 -c:a ac3 -b:a 192k h264_ac3.mkv
# 4. HEVC 10-bit MKV.
ff -f lavfi -i "$V" -f lavfi -i "$A" -c:v libx265 -preset veryfast -pix_fmt yuv420p10le -x265-params log-level=error:keyint=48 -c:a aac hevc10_aac.mkv
# 5. H.264 10-bit (Hi10P) MKV, common in older anime releases.
ff -f lavfi -i "$V" -f lavfi -i "$A" -c:v libx264 -preset veryfast -g 48 -pix_fmt yuv420p10le -c:a aac h264hi10_aac.mkv
# 6. MKV with embedded SRT and ASS tracks and an attached font.
ff -i h264_aac.mkv -i subs.srt -i subs.ass -map 0 -map 1 -map 2 -c copy -c:s:0 srt -c:s:1 ass \
   -metadata:s:s:0 language=eng -metadata:s:s:1 language=eng -metadata:s:s:1 title=Styled \
   -attach "$FONT" -metadata:s:t mimetype=font/ttf h264_subs.mkv
# 7. VP9/Opus WebM (plays in open-source Chromium too).
ff -f lavfi -i "$V" -f lavfi -i "$A" -c:v libvpx-vp9 -deadline realtime -cpu-used 8 -b:v 1M -g 48 -c:a libopus vp9_opus.webm
# 8-11. Other sound in MKV with H.264: FLAC, Opus, E-AC3, DTS.
ff -i h264_aac.mkv -f lavfi -i "$A" -map 0:v -map 1:a -c:v copy -c:a flac h264_flac.mkv
ff -i h264_aac.mkv -f lavfi -i "$A" -map 0:v -map 1:a -c:v copy -c:a libopus h264_opus.mkv
ff -i h264_aac.mkv -f lavfi -i "$A" -map 0:v -map 1:a -c:v copy -c:a eac3 h264_eac3.mkv
ff -i h264_aac.mkv -f lavfi -i "$A" -map 0:v -map 1:a -c:v copy -c:a dca -strict -2 h264_dts.mkv
ls -la
