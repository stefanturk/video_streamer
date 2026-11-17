#!/bin/bash
# Download MediaMTX into tools/mediamtx/ (not in git), checking the release checksum.
#   tools/fetch_mediamtx.sh        -> bin/      the Pi (linux arm64); tools/pi_install.sh copies it to the Pi
#   MAC=1 tools/fetch_mediamtx.sh  -> bin-mac/  this Mac (darwin arm64); tools/mac_show.sh runs it
set -eu
cd "$(dirname "$0")/mediamtx"
V=v1.21.2
if [ -n "${MAC:-}" ]; then F=mediamtx_${V}_darwin_arm64.tar.gz; D=bin-mac; else F=mediamtx_${V}_linux_arm64.tar.gz; D=bin; fi
mkdir -p "$D" && cd "$D"
[ -f VERSION ] && [ "$(cat VERSION)" = "$V" ] && [ -x mediamtx ] && { echo "mediamtx $V already in $D"; exit 0; }
curl -fsSL -o "$F" "https://github.com/bluenviron/mediamtx/releases/download/$V/$F"
curl -fsSL -o sums "https://github.com/bluenviron/mediamtx/releases/download/$V/checksums.sha256"
want=$(grep " \*\?$F\$" sums | cut -d' ' -f1)
got=$(shasum -a 256 "$F" | cut -d' ' -f1)
[ -n "$want" ] && [ "$want" = "$got" ] || { echo "checksum mismatch for $F"; exit 1; }
tar xzf "$F" mediamtx && rm -f "$F" sums && echo "$V" > VERSION
echo "mediamtx $V ready in tools/mediamtx/$D"
