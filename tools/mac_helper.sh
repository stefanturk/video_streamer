#!/bin/bash
# The Mac helper that receives the show from the Pi (and phones' 4K when the Mac is their destination).
#   tools/mac_helper.sh install    Video Streamer.app receives and files every set from every login on (and now); one Mac app
#                                  (2026-11-25). tools/pi_install.sh tells the Pi this Mac's name (<name>.local) and the key
#   tools/mac_helper.sh uninstall  stop starting it at login
#   tools/mac_helper.sh run        the supervisor itself (what launchd runs): the 2TB when it is plugged in (the archive: the Pi may then
#                                  clear its copy), else this Mac's own disk; it switches within ~5 s when the 2TB comes or goes
#   tools/mac_helper.sh start         by hand: the 2TB if it is plugged in (the archive), else this Mac's disk; stop | status | key
#   tools/mac_helper.sh start <folder> one fixed folder (never counted as the archive)
# While it runs it costs almost nothing: it only listens, and wakes up when the Pi polls or sends a piece.
HERE="$(cd "$(dirname "$0")" && pwd)"
STATE="$HOME/.video_streamer_helper"; PIDF="$STATE/pid"; PORT=9300
ARCHIVE_VOL="${VS_ARCHIVE_VOL:-/Volumes/2TB Storage}"
ARCHIVE_DEST="$ARCHIVE_VOL/video_streamer/inbox"
MAC_ROOT="${VS_MAC_ROOT:-$HOME/Movies/VideoStreamer}"
MAC_DEST="$MAC_ROOT/.incoming"
APP="/Applications/Video Streamer.app"
AGENT="$HOME/Library/LaunchAgents/lan.video.helper.plist"
mkdir -p "$STATE"
ip() { ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || echo "<this Mac's address>"; }
alive() { [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF")" 2>/dev/null; }
key() {   # one key for both destinations (each has its own state folder, so a part file never crosses drives)
  [ -s "$STATE/key" ] || python3 -c 'import secrets;print(secrets.token_urlsafe(12))' > "$STATE/key"
  for d in 2tb mac; do mkdir -p "$STATE/$d"; cp "$STATE/key" "$STATE/$d/key"; done
  cat "$STATE/key"
}
case "$1" in
  run)
    key >/dev/null
    cur=""; pid=""
    trap '[ -n "$pid" ] && kill "$pid" 2>/dev/null; exit 0' TERM INT
    while true; do
      if [ -d "$ARCHIVE_VOL" ]; then want=2tb; else want=mac; fi
      if [ "$want" != "$cur" ] || ! kill -0 "$pid" 2>/dev/null; then
        [ -n "$pid" ] && { kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null; }
        if [ $want = 2tb ]; then
          mkdir -p "$ARCHIVE_DEST"
          python3 "$HERE/mac_helper.py" --dest "$ARCHIVE_DEST" --state "$STATE/2tb" --port $PORT --require-mount --archive \
              --label "2TB" --kind mac --file-into "$ARCHIVE_VOL" >>"$STATE/helper.out" 2>&1 &
        else
          mkdir -p "$MAC_DEST"
          python3 "$HERE/mac_helper.py" --dest "$MAC_DEST" --state "$STATE/mac" --port $PORT --label "Mac disk" \
              --kind mac --archive --file-into "$MAC_ROOT" >>"$STATE/helper.out" 2>&1 &
        fi
        pid=$!; cur=$want; echo "$(date '+%F %T') helper on $want (pid $pid)" >>"$STATE/helper.out"
      fi
      sleep 5
    done;;
  install)
    # 2026-11-25 (the owner): ONE Mac app. Video Streamer.app starts itself at login (receiving and filing every set); this only turns that on.
    [ -d "$APP" ] || { echo "Build the app first (./make_app.sh, or from Steezy Studio): $APP is missing"; exit 1; }
    alive && "$0" stop >/dev/null
    launchctl unload "$AGENT" 2>/dev/null; rm -f "$AGENT"                       # the old agent of 2026-11-24, if any
    "$APP/Contents/MacOS/Video Streamer" --login on      # loading the agent starts it now too (only one copy ever runs)
    echo "Video Streamer receives and files every set from now on, from login. macOS asks once about the 2TB: click Allow.";;
  uninstall)
    [ -d "$APP" ] && "$APP/Contents/MacOS/Video Streamer" --login off; launchctl unload -w "$AGENT" 2>/dev/null; rm -f "$AGENT"
    echo "no longer started at login";;
  start)
    if alive; then echo "already running (pid $(cat "$PIDF"))"; else
      key >/dev/null
      if [ -z "$2" ] && [ -d "$ARCHIVE_VOL" ]; then
        # no folder given and the 2TB is plugged in: the archive, so the Pi may clear its copy of each file verified there
        DEST="$ARCHIVE_DEST"; mkdir -p "$DEST"; EXTRA=(--archive --require-mount --label 2TB --kind mac --file-into "$ARCHIVE_VOL"); ST="$STATE/2tb"
      else
        DEST="${2:-$MAC_DEST}"; EXTRA=(--label "Mac disk" --kind mac); ST="$STATE/mac"
        [ -z "$2" ] && EXTRA+=(--archive --file-into "$MAC_ROOT")     # 2026-11-25 (the owner): safe on the Mac is enough for the Pi to clear its copy
      fi
      # caffeinate -i keeps the Mac from idle-sleeping only while the helper runs; the helper itself needs no other power setting
      nohup caffeinate -i python3 "$HERE/mac_helper.py" --dest "$DEST" --state "$ST" --port $PORT "${EXTRA[@]}" >>"$STATE/helper.out" 2>&1 &
      echo $! >"$PIDF"; sleep 1
      alive || { echo "failed to start, see $STATE/helper.out"; exit 1; }
    fi
    echo "Mac helper running."; echo "  address: http://$(ip):$PORT"; echo "  key:     $(cat "$STATE/key" 2>/dev/null)"
    echo "  files go to: ${DEST:-$HOME/Movies/VideoStreamer}/<phone>/";;
  stop) alive && { pkill -P "$(cat "$PIDF")"; kill "$(cat "$PIDF")"; rm -f "$PIDF"; echo stopped; } || echo "not running";;
  status) curl -s -H "X-Helper-Key: $(cat "$STATE/key")" http://127.0.0.1:$PORT/status | head -c 400; echo;;
  key) key;;
  *) echo "usage: $0 install | uninstall | run | start [dest] | stop | status | key"; exit 1;;
esac
