#!/bin/bash
# Pull every recording from a phone (including half-finished hidden ones), check each, and repair broken ones automatically.
# Usage: tools/pull_recordings.sh [dest_dir]     (target a phone with ANDROID_SERIAL=ip:port; default: first found)
# Originals are never modified: a repaired copy is written next to the broken one as *_repaired.mp4.
set -u
cd "$(dirname "$0")/.."
DEST="${1:-$HOME/Movies/video_streamer}"; mkdir -p "$DEST"
SER=$(tools/phone.sh connect) || exit 1
LIST=$(adb -s "$SER" shell 'ls -A /sdcard/DCIM/VideoStreamer/ 2>/dev/null' | tr -d '\r' | grep -E '(^|\.pending-[0-9]+-)VS_.*\.mp4$')
[ -z "$LIST" ] && { echo "no recordings on the phone"; exit 0; }
GOOD=""
echo "$LIST" | while read -r f; do
  clean=$(echo "$f" | sed -E 's/^\.pending-[0-9]+-//')
  [ -s "$DEST/$clean" ] && continue
  adb -s "$SER" pull "/sdcard/DCIM/VideoStreamer/$f" "$DEST/$clean" >/dev/null 2>&1 && echo "pulled $clean"
done
# first pass: find a good file to borrow SPS/PPS from; second pass: repair the broken ones
for f in "$DEST"/VS_*.mp4; do
  case "$f" in *_repaired.mp4) continue;; esac
  ffprobe -v error -show_entries format=duration -of csv=p=0 "$f" >/dev/null 2>&1 && { GOOD="$f"; break; }
done
for f in "$DEST"/VS_*.mp4; do
  case "$f" in *_repaired.mp4) continue;; esac
  if ffprobe -v error -show_entries format=duration -of csv=p=0 "$f" >/dev/null 2>&1; then echo "ok        $(basename "$f")"; continue; fi
  out="${f%.mp4}_repaired.mp4"; [ -s "$out" ] && { echo "repaired  $(basename "$f") (already)"; continue; }
  if [ -z "$GOOD" ]; then echo "BROKEN    $(basename "$f") — no good recording here to borrow settings from; pull one good file first"; continue; fi
  echo "BROKEN    $(basename "$f") — repairing"
  python3 -I tools/repair_recording.py "$f" --ref "$GOOD" -o "$out" || echo "repair failed for $f"
done
