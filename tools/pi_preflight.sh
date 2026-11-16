#!/bin/bash
# READ-ONLY check of the stage-lighting Pi (stagepi, 192.168.8.161) before host.local goes on it.
# It changes nothing: no installs, no restarts, no files written. It only reads what the Pi has.
# It reaches the Pi through stage_lighting's own hop script (house network -> router -> Pi).
#
#   tools/pi_preflight.sh
set -u
PISSH="${PISSH:-$HOME/Desktop/Python/stage_lighting/scripts/pissh.sh}"
[ -x "$PISSH" ] || { echo "no $PISSH"; exit 1; }
"$PISSH" 'set +e
echo "== machine";      uname -a; cat /proc/device-tree/model 2>/dev/null; echo; head -4 /etc/os-release
echo "== uptime/load";  uptime
echo "== memory";       free -m
echo "== disk";         df -h / /dev/shm | sed 1d
echo "== temp/throttle"; vcgencmd measure_temp 2>/dev/null; vcgencmd get_throttled 2>/dev/null
echo "== cpu top 5";    ps -eo pcpu,pmem,comm --sort=-pcpu | head -6
echo "== python";       python3 --version
echo "== ffmpeg";       (command -v ffmpeg && ffmpeg -hide_banner -version | head -1) || echo "ffmpeg: MISSING"
echo "== ffmpeg srt";   ffmpeg -hide_banner -protocols 2>/dev/null | grep -x " *srt" || echo "libsrt: MISSING"
echo "== ffmpeg hw";    ffmpeg -hide_banner -decoders 2>/dev/null | grep -i "v4l2m2m\|h264_" | head -3
echo "== mpv";          (command -v mpv && mpv --version | head -1) || echo "mpv: MISSING"
echo "== hdmi";         for c in /sys/class/drm/card*-HDMI-A-*; do echo "$(basename $c): $(cat $c/status 2>/dev/null) $(head -1 $c/modes 2>/dev/null)"; done
echo "== kms";          grep -E "^dtoverlay=vc4|^gpu_mem" /boot/firmware/config.txt /boot/config.txt 2>/dev/null
echo "== groups";       id
echo "== listening";    ss -ltnup 2>/dev/null | awk "NR>1{print \$1, \$5}" | sort -u
echo "== services";     systemctl is-active stage_lighting nginx dnsmasq 2>/dev/null | paste -sd" " -
echo "== network";      ip -br addr | grep -v "^lo"; iw dev 2>/dev/null | grep -E "Interface|ssid|channel"
echo "== video_streamer"; ls -d ~/video_streamer 2>/dev/null || echo "not installed"
'
