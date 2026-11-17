#!/bin/bash
# Download MediaMTX for the Pi (linux arm64) into tools/mediamtx/bin/ (not in git), checking the release checksum.
# tools/pi_install.sh copies it to the Pi when it is there.
set -eu
cd "$(dirname "$0")/mediamtx"
V=v1.21.2
F=mediamtx_${V}_linux_arm64.tar.gz
mkdir -p bin && cd bin
[ -x mediamtx ] && ./mediamtx --version 2>/dev/null | grep -q "$V" 2>/dev/null && { echo "mediamtx $V already here"; exit 0; }
curl -fsSL -o "$F" "https://github.com/bluenviron/mediamtx/releases/download/$V/$F"
curl -fsSL -o sums "https://github.com/bluenviron/mediamtx/releases/download/$V/checksums.sha256"
want=$(grep " \*\?$F\$" sums | cut -d' ' -f1)
got=$(shasum -a 256 "$F" | cut -d' ' -f1)
[ -n "$want" ] && [ "$want" = "$got" ] || { echo "checksum mismatch for $F"; exit 1; }
tar xzf "$F" mediamtx && rm -f "$F" sums && echo "$V" > VERSION
echo "mediamtx $V ready in tools/mediamtx/bin"
