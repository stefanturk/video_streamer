#!/bin/bash
# Check the Pi's Wi-Fi-side firewall from the Mac (on the home network, or the the rig's router Wi-Fi with the Pi's Wi-Fi address): traffic to the Pi's Wi-Fi address comes in through wlan0, so this tests the real rules.
#   tools/pi_firewall_check.sh [wifi-ip] [wired-ip]
WIFI="${1:-192.168.68.53}"; WIRED="${2:-192.168.8.161}"; bad=0
open()   { nc -z -G 4 "$1" "$2" >/dev/null 2>&1; }
want_open()   { if open "$1" "$2"; then echo "PASS  $1:$2 answers"; else echo "FAIL  $1:$2 should answer"; bad=1; fi; }
want_closed() { if open "$1" "$2"; then echo "FAIL  $1:$2 should be closed"; bad=1; else echo "PASS  $1:$2 is closed"; fi; }
for p in 80 443 9200 8889 9300 9000 8200; do want_open "$WIFI" "$p"; done
for p in 22; do want_closed "$WIFI" "$p"; done
if open "$WIRED" 22 || open "$WIRED" 80; then
  for p in 22 9000 80; do want_open "$WIRED" "$p"; done      # the show's own network is untouched
else
  echo "SKIP  $WIRED (the wired side) isn't reachable from this network"
fi
exit $bad
