#!/bin/bash
# Pull the newest VS_*.mp4 from the phone and verify it is real 4K at a real bitrate, decodes clean, and is not black.
# Usage: tools/check_recording.sh [local_file]   (no arg: pull newest from the phone)
set -u
cd "$(dirname "$0")/.."
OUT="${TMPDIR:-/tmp}/vs_check"; mkdir -p "$OUT"
if [ -n "${1:-}" ]; then F="$1"; else
  SER=$(tools/phone.sh connect) || exit 1
  N=$(adb -s "$SER" shell 'ls -t /sdcard/DCIM/VideoStreamer/VS_*.mp4 2>/dev/null | head -1' | tr -d '\r')
  [ -z "$N" ] && { echo "FAIL: no VS_*.mp4 on phone"; exit 1; }
  adb -s "$SER" pull "$N" "$OUT/" >/dev/null 2>&1; F="$OUT/$(basename "$N")"
fi
W=$(ffprobe -v error -select_streams v:0 -show_entries stream=width -of default=nw=1:nk=1 "$F")
H=$(ffprobe -v error -select_streams v:0 -show_entries stream=height -of default=nw=1:nk=1 "$F")
DUR=$(ffprobe -v error -show_entries format=duration -of default=nw=1:nk=1 "$F")
SIZE=$(stat -f%z "$F" 2>/dev/null || stat -c%s "$F")
BR=$(python3 -I -c "print(int($SIZE*8/$DUR))")
CODEC=$(ffprobe -v error -select_streams v:0 -show_entries stream=codec_name -of csv=p=0 "$F")
echo "file=$F ${W}x${H} codec=$CODEC duration=${DUR}s size=${SIZE} bitrate=$((BR/1000)) kbps"
FAIL=0
[ "$W" = 3840 ] && [ "$H" = 2160 ] || { echo "FAIL: not 3840x2160"; FAIL=1; }
[ "$BR" -ge 35000000 ] || { echo "FAIL: bitrate under 35 Mbps"; FAIL=1; }
ERR=$(ffmpeg -v error -i "$F" -f null - 2>&1 | grep -v "non monotonically increasing dts" | head -3); [ -z "$ERR" ] || { echo "FAIL: decode errors: $ERR"; FAIL=1; }
YAVG=$(ffmpeg -v error -i "$F" -vf "fps=1,scale=320:-1,signalstats,metadata=mode=print:key=lavfi.signalstats.YAVG:file=-" -an -f null - 2>/dev/null | awk -F= '/YAVG/ {s+=$2;n++} END {if(n) printf "%d", s/n; else print 0}')
echo "mean luma (0-255)=$YAVG"
[ "$YAVG" -ge 10 ] || { echo "FAIL: picture is black"; FAIL=1; }
[ $FAIL = 0 ] && echo "PASS" || exit 1
