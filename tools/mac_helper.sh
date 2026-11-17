#!/bin/bash
# Start, stop or check the Mac helper that receives 4K files from the phones.
#   tools/mac_helper.sh start [dest-folder]   -> prints the address and key to type into the iPad (Storage > Mac)
#   tools/mac_helper.sh stop | status | key
# While it runs it costs almost nothing: it only listens, and wakes up when the Pi polls or a phone sends a piece.
HERE="$(cd "$(dirname "$0")" && pwd)"
STATE="$HOME/.video_streamer_helper"; PIDF="$STATE/pid"; PORT=9300
mkdir -p "$STATE"
ip() { ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || echo "<this Mac's address>"; }
alive() { [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF")" 2>/dev/null; }
case "$1" in
  start)
    if alive; then echo "already running (pid $(cat "$PIDF"))"; else
      DEST="${2:-$HOME/Movies/VideoStreamer}"
      # caffeinate -i keeps the Mac from idle-sleeping only while the helper runs; the helper itself needs no other power setting
      nohup caffeinate -i python3 "$HERE/mac_helper.py" --dest "$DEST" --state "$STATE" --port $PORT >>"$STATE/helper.out" 2>&1 &
      echo $! >"$PIDF"; sleep 1
      alive || { echo "failed to start, see $STATE/helper.out"; exit 1; }
    fi
    echo "Mac helper running."; echo "  address: http://$(ip):$PORT"; echo "  key:     $(cat "$STATE/key" 2>/dev/null)"
    echo "  files go to: ${DEST:-$HOME/Movies/VideoStreamer}/<phone>/";;
  stop) alive && { pkill -P "$(cat "$PIDF")"; kill "$(cat "$PIDF")"; rm -f "$PIDF"; echo stopped; } || echo "not running";;
  status) alive && echo "running (pid $(cat "$PIDF")), address http://$(ip):$PORT" && curl -s -H "X-Helper-Key: $(cat "$STATE/key")" http://127.0.0.1:$PORT/status; echo || echo "not running";;
  key) cat "$STATE/key";;
  *) echo "usage: $0 start [dest] | stop | status | key"; exit 1;;
esac
