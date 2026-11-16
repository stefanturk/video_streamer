#!/bin/bash
# End-to-end check of the switcher over real SRT with no phones: two fake phones (Docker ffmpeg) send SRT; the second starts late.
# Usage: tools/switcher_demo.sh     Writes out/switcher_demo.ts and prints which angle was on screen when.
set -u
cd "$(dirname "$0")/.."
IMG=videostreamer-receiver
docker image inspect $IMG >/dev/null 2>&1 || docker build -q -t $IMG tools/receiver/ >/dev/null
mkdir -p out /tmp/vsdemo
for c in red blue; do
  [ -s /tmp/vsdemo/$c.ts ] || ffmpeg -v error -y -f lavfi -i "color=c=$c:s=320x180:r=30" -t 20 -c:v libx264 -preset ultrafast -profile:v baseline -g 30 -bf 0 -pix_fmt yuv420p -f mpegts /tmp/vsdemo/$c.ts
done
phone() {  # name port delay
  ( sleep "$3"; docker run --rm -v /tmp/vsdemo:/d $IMG ffmpeg -v error -re -i /d/$1.ts -c copy -f mpegts "srt://host.docker.internal:$2?mode=caller&latency=300" >/tmp/vsdemo/phone_$1.log 2>&1 ) &
}
python3 -m vsswitch.run --docker --src red=9100 --src blue=9101 --hold 3 --seconds 22 > out/switcher_demo.ts 2> /tmp/vsdemo/switcher.log &
SW=$!
phone red 9100 3; phone blue 9101 9
wait $SW; docker ps -q --filter ancestor=$IMG | xargs -r docker kill >/dev/null 2>&1
cat /tmp/vsdemo/switcher.log | grep -v waiting
echo "decode errors: $(ffmpeg -v error -i out/switcher_demo.ts -f null - 2>&1 | wc -l | tr -d ' ')"
ffmpeg -v error -i out/switcher_demo.ts -vf scale=2:2 -f rawvideo -pix_fmt rgb24 - | python3 -I -c "
import sys
raw=sys.stdin.buffer.read(); f=12; seq=[]
for i in range(0,len(raw)-f+1,f):
    r,g,b=raw[i],raw[i+1],raw[i+2]; seq.append('red' if r>150 and g<100 else 'blue' if b>150 and r<100 else '?')
runs=[];n=1
for a,b in zip(seq,seq[1:]):
    if a==b:n+=1
    else:runs.append((a,round(n/30,1)));n=1
runs.append((seq[-1],round(n/30,1))); print('on screen (angle, seconds):',runs)"
