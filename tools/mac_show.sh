#!/bin/bash
# Run the Video Streamer server on this Mac for a test with phones only (no Pi, no iPad), on any Wi-Fi (e.g. the home network):
#   - phones stream SRT to this Mac on ports 9100+ (Docker ffmpeg; OBS keeps 9000/9001)
#   - the control room opens at http://localhost:9200 on this Mac, /watch at http://localhost:9200/watch
#   - MediaMTX (MAC=1 tools/fetch_mediamtx.sh) gives the near-live WebRTC program view; without it the page falls back to HLS
#   - every phone adb can see is pointed at this Mac and its app started
# Usage: tools/mac_show.sh                 (HDMI=1 SCREEN=1 tools/mac_show.sh also plays the program full screen in mpv)
#        LIGHTS=http://<lights address>/state tools/mac_show.sh   to use stage_lighting's mixer levels (silence logo, Smart)
set -euo pipefail
cd "$(dirname "$0")/.."
SCREEN=${SCREEN:-1}
IP=$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || echo 127.0.0.1)
SERVER="http://$IP:9200"
mkdir -p out/mac

# the phones: save this Mac as their server and (re)start the app; a phone not on adb gets it typed in (long-press the status)
if command -v adb >/dev/null; then
  for d in $(adb devices | awk 'NR>1 && $2=="device" {print $1}'); do
    adb -s "$d" shell am start -n org.videostreamer.app/.MainActivity --es server "$SERVER" >/dev/null 2>&1 \
      && echo "  phone $d -> $SERVER" || echo "  phone $d: could not start the app"
  done
fi

PIDS=()
cleanup() { for p in "${PIDS[@]:-}"; do [ -n "$p" ] && kill "$p" 2>/dev/null || true; done; }
trap cleanup EXIT
caffeinate -dimsu -w $$ & PIDS+=($!)        # no sleep (screen or Wi-Fi) while the show runs
WEBRTC=()
if [ -x tools/mediamtx/bin-mac/mediamtx ]; then
  tools/mediamtx/bin-mac/mediamtx tools/mediamtx/mediamtx-mac.yml > out/mac/mediamtx.log 2>&1 & PIDS+=($!)
  WEBRTC=(--webrtc-srt udp://127.0.0.1:8891 --tls-port 9443)    # MediaMTX also relays the guests' cameras (/film)
else
  echo "  (no MediaMTX: run MAC=1 tools/fetch_mediamtx.sh for the near-live program view)"
fi

cat <<MSG

  Video Streamer on this Mac
  --------------------------
  Control room : http://localhost:9200        (other devices: $SERVER)
  Watch        : http://localhost:9200/watch
  Guests join  : https://$IP:9443/film     (tap through the certificate warning)
  Phones       : adb shell am start -n org.videostreamer.app/.MainActivity --es server $SERVER
                 (or long-press the status text on the phone and type $SERVER)

MSG
LIGHTS=${LIGHTS:-http://127.0.0.1:9000/state}
ARGS=(--docker --port 9200 --srt-base 9100 --settings out/mac/settings.json --assets assets --lights "$LIGHTS" ${WEBRTC[@]+"${WEBRTC[@]}"})
if [ -n "${RECORD_DIR:-}" ]; then      # try the Pi's recording on the Mac: RECORD_DIR=out/mac/rec tools/mac_show.sh
  mkdir -p "$RECORD_DIR"; ARGS+=(--record-dir "$RECORD_DIR" --record-allow-root --record-floor-gb 1)
fi
if [ -n "${WEBCAM:-}" ]; then          # the Mac's own camera as the USB camera: WEBCAM=avfoundation:0 tools/mac_show.sh
  ARGS+=(--webcam "$WEBCAM")
fi
if [ -n "${HDMI:-}" ]; then
  MPV="mpv --no-terminal --really-quiet --profile=low-latency --untimed --no-cache --demuxer-lavf-o=fflags=+nobuffer --fs --fs-screen=$SCREEN --keep-open=no -"
  ARGS+=(--hdmi-cmd "$MPV")
fi
python3 -m vsapp "${ARGS[@]}"
