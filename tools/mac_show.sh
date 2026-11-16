#!/bin/bash
# Run host.local on this Mac for a real test with phones (no Pi needed):
#   - phones stream SRT to this Mac on ports 9100+ (OBS keeps 9000/9001)
#   - the program plays full screen in mpv on screen $SCREEN (1 = the TV/monitor on HDMI, 0 = the laptop screen)
#   - the iPad opens http://<this Mac>:9200, TV browsers open http://<this Mac>:9200/watch
# Usage: tools/mac_show.sh            (SCREEN=0 tools/mac_show.sh to use the laptop screen; NOHDMI=1 for web only)
#        LIGHTS=http://host.local/state tools/mac_show.sh   to use stage_lighting's mixer levels (silence logo, Smart)
set -euo pipefail
cd "$(dirname "$0")/.."
SCREEN=${SCREEN:-1}
IP=$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || echo 127.0.0.1)
mkdir -p out/mac
MPV="mpv --no-terminal --really-quiet --profile=low-latency --untimed --no-cache --demuxer-lavf-o=fflags=+nobuffer --fs --fs-screen=$SCREEN --keep-open=no -"
cat <<MSG

  host.local on this Mac
  ---------------------
  iPad control room : http://$IP:9200
  TV browsers       : http://$IP:9200/watch
  Phones            : adb shell am start -n org.videostreamer.app/.MainActivity --es server http://$IP:9200
                      (or long-press the status text on the phone and type http://$IP:9200)

MSG
LIGHTS=${LIGHTS:-http://127.0.0.1:9000/state}
if [ -n "${NOHDMI:-}" ]; then
  exec python3 -m vsapp --docker --port 9200 --srt-base 9100 --settings out/mac/settings.json --assets assets --lights "$LIGHTS"
fi
exec python3 -m vsapp --docker --port 9200 --srt-base 9100 --settings out/mac/settings.json --assets assets --lights "$LIGHTS" --hdmi-cmd "$MPV"
