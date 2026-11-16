#!/bin/bash
# SRT listener on the Mac, in Docker (the Mac's ffmpeg has no libsrt). Saves the incoming stream and prints a report.
# Usage: tools/receive.sh [seconds]   (default 30). Phone destination: <this Mac's IP>:9000
set -u
cd "$(dirname "$0")/.."
SECS=${1:-30}
IMG=videostreamer-receiver
docker image inspect $IMG >/dev/null 2>&1 || docker build -q -t $IMG tools/receiver/ >/dev/null
mkdir -p out; rm -f out/received.ts
echo "Mac IP: $(ipconfig getifaddr en0)  -> phone destination $(ipconfig getifaddr en0):9000"
docker run --rm -p 9000:9000/udp -v "$PWD/out":/out $IMG \
  ffmpeg -v warning -y -t "$SECS" -i "srt://0.0.0.0:9000?mode=listener&latency=500" -c copy /out/received.ts
if [ -s out/received.ts ]; then
  ffprobe -v error -select_streams v:0 -show_entries stream=codec_name,width,height -of default=nw=1 out/received.ts
  D=$(ffprobe -v error -show_entries format=duration -of default=nw=1:nk=1 out/received.ts); S=$(stat -f%z out/received.ts)
  echo "duration=${D}s size=${S} bytes bitrate=$(python3 -I -c "print(int($S*8/$D/1000))") kbps"
  echo "keyframes: $(ffprobe -v error -select_streams v:0 -show_frames -show_entries frame=pict_type -of csv=p=0 out/received.ts | grep -c I)"
  echo "decode errors: $(ffmpeg -v error -i out/received.ts -f null - 2>&1 | grep -vc 'non monotonically')"
else echo "nothing received"; fi
