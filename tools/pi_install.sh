#!/bin/bash
# Install or update the Video Streamer server on the stage-lighting Pi (stagepi, 192.168.8.161).
# CHANGES THE PI: copies the code to ~/video_streamer and (re)installs the video_streamer systemd service.
# It never touches stage_lighting's files or service. Run it only with the owner's OK.
#
#   tools/pi_install.sh            copy code + install/restart the service (and the mixer relay, tools/pi_mixer_relay.sh)
#   tools/pi_install.sh --sim      also copy the Mac's sim clips (out/sim) so the soak can run on the Pi
#   tools/pi_install.sh --no-start copy + install the unit but leave the service stopped
#   tools/pi_install.sh --sd-storage  also run the storage helper on the SD card (tests only: ~/vs_store, 2 GB kept free): phones send
#                                  their 4K there and the Pi records guests there. Until the 2TB is mounted this is the destination.
#   tools/pi_install.sh --drives   the Pi picks its drive itself (docs/pi-drive-setup.md; run `pi_drive.sh setup --apply` on the Pi first):
#                                  PI RECORD, else an approved lent drive, else the SD card (use together with --sd-storage).
#                                  Adds a storage helper for each (ports 9301 PI RECORD, 9302 lent drive) and starts vsapp with --drives.
#   tools/pi_install.sh --multitrack  also record the desk's channels (one 24-bit WAV each, "<show> Audio") beside the video, from
#                                  stage_lighting's VST2 tap on UDP 9411 (settings.json ui24.video_tap_multitrack; docs/multitrack.md)
#
# Same safe pattern as stage_lighting/scripts/pideploy.sh: scp through the router hop (never pipe files
# through ssh stdin), check the sha256 on the Pi, compile-check, then swap in.
set -eu
cd "$(dirname "$0")/.."
SL="$HOME/Desktop/Python/stage_lighting"
PISSH="$SL/scripts/pissh.sh"
SIM=0; START=1; SDS=0; DRV=0; MT=0
for a in "$@"; do
    case "$a" in --sim) SIM=1;; --no-start) START=0;; --sd-storage) SDS=1;; --drives) DRV=1;; --multitrack) MT=1;; *) echo "unknown option $a"; exit 2;; esac
done

TAR="$(mktemp -t vsapp_pi).tgz"
trap 'rm -f "$TAR"' EXIT
items="vsapp vsswitch tools/soak.py tools/pi_preflight.sh tools/mac_helper.py tools/mixer_relay.py tools/pi_drive.sh tools/pi_avahi_videostreamer.service"
# The two heavy parts (assets 66 MB, MediaMTX 115 MB) change rarely: they are sent only when their content hash differs from the
# one the Pi kept at its last install (2026-11-29: every install was shipping 128 MB through the router hop, 7-14 minutes).
heavy=""
[ -d assets ] && heavy="$heavy assets"
[ -x tools/mediamtx/bin/mediamtx ] && heavy="$heavy tools/mediamtx" || echo "note: no MediaMTX (run tools/fetch_mediamtx.sh): the iPad preview stays on HLS"
HEAVY_SHA="$(for h in $heavy; do find "$h" -type f ! -name .DS_Store | LC_ALL=C sort | while read -r f; do shasum -a 256 "$f"; done; done | shasum -a 256 | cut -d' ' -f1)"
PI_SHA="$("$PISSH" 'cat ~/video_streamer/.heavy_sha 2>/dev/null; true' | tr -d '[:space:]')"
if [ -n "$heavy" ] && [ "$HEAVY_SHA" = "$PI_SHA" ]; then echo "assets and MediaMTX: unchanged on the Pi, not sent"; SKIPHEAVY=1; else items="$items $heavy"; SKIPHEAVY=0; fi
[ "$SIM" = 1 ] && items="$items out/sim"
COPYFILE_DISABLE=1 tar czf "$TAR" --no-xattrs --exclude __pycache__ --exclude tests --exclude 'showlog.jsonl' $items
want="$(shasum -a 256 "$TAR" | cut -d' ' -f1)"
echo "package: $(du -h "$TAR" | cut -f1) ($items)"

"$PISSH" true                                    # refreshes stage_lighting/.pi_hop if the router moved
HOP="$(cat "$SL/.pi_hop")"
PW="$(cd "$SL" && jq -r .router_password secrets.local.json)"
sshpass -p "$PW" scp -q -o LogLevel=ERROR -o StrictHostKeyChecking=no \
    -o ProxyCommand="sshpass -p '$PW' ssh -o LogLevel=ERROR -o HostKeyAlgorithms=+ssh-rsa -o PubkeyAcceptedAlgorithms=+ssh-rsa -o KexAlgorithms=+diffie-hellman-group14-sha1 -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$SL/scripts/router_known_hosts -o HostKeyAlias=party-machine-router -W %h:%p root@$HOP" \
    "$TAR" "stefan@192.168.8.161:/tmp/vsapp_pi.tgz"

"$PISSH" "set -e
[ \"\$(sha256sum /tmp/vsapp_pi.tgz | cut -d' ' -f1)\" = $want ] || { echo 'checksum mismatch'; exit 1; }
rm -rf /tmp/vsapp_new && mkdir -p /tmp/vsapp_new && tar xzf /tmp/vsapp_pi.tgz -C /tmp/vsapp_new
python3 -m compileall -q /tmp/vsapp_new/vsapp /tmp/vsapp_new/vsswitch >/dev/null
mkdir -p ~/video_streamer
# MediaMTX not sent (unchanged): carry the Pi's own copy into the new tools folder, which replaces the old one whole
if [ ! -e /tmp/vsapp_new/tools/mediamtx ] && [ -e ~/video_streamer/tools/mediamtx ]; then mkdir -p /tmp/vsapp_new/tools; cp -a ~/video_streamer/tools/mediamtx /tmp/vsapp_new/tools/mediamtx; fi
for d in vsapp vsswitch tools assets out/sim; do
  [ -e /tmp/vsapp_new/\$d ] || continue
  mkdir -p ~/video_streamer/\$(dirname \$d)
  rm -rf ~/video_streamer/\$d.old; [ -e ~/video_streamer/\$d ] && mv ~/video_streamer/\$d ~/video_streamer/\$d.old
  mv /tmp/vsapp_new/\$d ~/video_streamer/\$d; rm -rf ~/video_streamer/\$d.old
done
rm -rf /tmp/vsapp_new /tmp/vsapp_pi.tgz
echo $HEAVY_SHA > ~/video_streamer/.heavy_sha
cat > /tmp/video_streamer.service <<'UNIT'
[Unit]
Description=Video Streamer (phones -> TVs switcher)
After=network-online.target stage_lighting.service
Wants=network-online.target

[Service]
User=stefan
WorkingDirectory=/home/stefan/video_streamer
ExecStart=/usr/bin/python3 -u -m vsapp --port 9200 --also-port 80 --srt-base 9100 --hdmi pi --lights http://127.0.0.1:9000/state --hls-dir /run/video_lan/hls --webrtc-srt srt://127.0.0.1:8890 --tls-port 443 --show-audio 9410
Restart=always
RestartSec=3
# glibc gives each thread its own malloc arena; with ~32 threads that crept from 120 to 220+ MB in 12 min on the Pi.
# Two arenas held it flat at 95-130 MB over 15 min (2026-11-16). The cap is a backstop so the lights never starve.
Environment=MALLOC_ARENA_MAX=2
# The USB camera's reader runs a little ahead of the rest of the app (still below the lights): see vsswitch/run.py cam_nice_prefix.
Environment=VS_CAM_NICE=-3
# The program segments live in RAM here. Not /dev/shm: logind (RemoveIPC) wipes stefan's /dev/shm files whenever his last ssh
# session closes, which left the iPad program view black (2026-11-16).
RuntimeDirectory=video_lan
MemoryMax=500M
MemorySwapMax=0
# The lights always win: lower CPU and IO priority than stage_lighting.
Nice=5
IOSchedulingClass=best-effort
IOSchedulingPriority=6
SupplementaryGroups=video render audio
# Port 80 so bare http://the Video Streamer server and http://watch.lan work (router DNS points both names at this Pi).
AmbientCapabilities=CAP_NET_BIND_SERVICE CAP_SYS_NICE

[Install]
WantedBy=multi-user.target
UNIT
if [ $SDS = 1 ]; then
  mkdir -p ~/vs_store/phones ~/vs_store/guests ~/vs_store/state
  sed -i 's|^ExecStart=.*|& --store sd=http://127.0.0.1:9300,/home/stefan/vs_store/state/key --record-dir /home/stefan/vs_store/guests --record-allow-root --record-floor-gb 2|; s|^After=network-online.target stage_lighting.service|After=network-online.target stage_lighting.service video_helper_sd.service|' /tmp/video_streamer.service
  cat > /tmp/video_helper_sd.service <<'UNIT'
[Unit]
Description=Video Streamer storage helper (SD card, tests only)
After=network-online.target

[Service]
User=stefan
WorkingDirectory=/home/stefan/video_streamer
ExecStart=/usr/bin/python3 -u tools/mac_helper.py --dest /home/stefan/vs_store/phones --state /home/stefan/vs_store/state --port 9300 --floor-gb 2 --require-mount --allow-root --label 'Pi SD card' --kind pi-sd
Restart=always
RestartSec=3
MemoryMax=200M
MemorySwapMax=0
Nice=5
IOSchedulingClass=best-effort
IOSchedulingPriority=6

[Install]
WantedBy=multi-user.target
UNIT
  sudo install -m 644 /tmp/video_helper_sd.service /etc/systemd/system/video_helper_sd.service && rm /tmp/video_helper_sd.service
fi
if [ $MT = 1 ]; then
  sed -i 's|^ExecStart=.*|& --multitrack-port 9411|' /tmp/video_streamer.service
fi
if [ $DRV = 1 ]; then
  mkdir -p ~/vs_store/state_pirecord ~/vs_store/state_guest
  sed -i 's|^ExecStart=.*|& --drives --store pirecord=http://127.0.0.1:9301,/home/stefan/vs_store/state_pirecord/key --store guest=http://127.0.0.1:9302,/home/stefan/vs_store/state_guest/key|' /tmp/video_streamer.service
  cat > /tmp/video_helper_pirecord.service <<'UNIT'
[Unit]
Description=Video Streamer storage helper (PI RECORD drive)
After=network-online.target

[Service]
User=stefan
WorkingDirectory=/home/stefan/video_streamer
ExecStart=/usr/bin/python3 -u tools/mac_helper.py --dest /mnt/vs/pirecord/video_streamer/phones --state /home/stefan/vs_store/state_pirecord --port 9301 --floor-gb 20 --require-mount --label 'PI RECORD' --kind pi-record
Restart=always
RestartSec=3
MemoryMax=200M
MemorySwapMax=0
Nice=5
IOSchedulingClass=best-effort
IOSchedulingPriority=6

[Install]
WantedBy=multi-user.target
UNIT
  sed 's|PI RECORD drive|lent guest drive|; s|/mnt/vs/pirecord/|/mnt/vs/guest/|; s|state_pirecord|state_guest|; s|--port 9301|--port 9302|; s|--label .PI RECORD.|--label Guest|; s|--kind pi-record|--kind pi-guest|' /tmp/video_helper_pirecord.service > /tmp/video_helper_guest.service
  sudo install -m 644 /tmp/video_helper_pirecord.service /etc/systemd/system/video_helper_pirecord.service && rm /tmp/video_helper_pirecord.service
  sudo install -m 644 /tmp/video_helper_guest.service /etc/systemd/system/video_helper_guest.service && rm /tmp/video_helper_guest.service
fi
# When nginx is running on the Pi it owns port 80 and forwards to this app on 9200: the app must not also bind 80, or it crash-loops
# with "Address already in use".
systemctl is-active --quiet nginx && sed -i 's| --also-port 80||' /tmp/video_streamer.service
sudo install -m 644 /tmp/video_streamer.service /etc/systemd/system/video_streamer.service && rm /tmp/video_streamer.service
if [ -x ~/video_streamer/tools/mediamtx/bin/mediamtx ]; then
cat > /tmp/video_mediamtx.service <<'UNIT'
[Unit]
Description=Video Streamer WebRTC preview (MediaMTX)
After=network-online.target
Wants=network-online.target

[Service]
User=stefan
WorkingDirectory=/home/stefan/video_streamer/tools/mediamtx
# the config that runs = the repo's, plus Cloudflare relay servers when this Pi has a key (render_conf.py never fails: worst case it is a plain copy)
RuntimeDirectory=video_mediamtx
RuntimeDirectoryMode=0700
ExecStartPre=/bin/sh -c '/usr/bin/python3 /home/stefan/video_streamer/tools/mediamtx/render_conf.py /home/stefan/video_streamer/tools/mediamtx/mediamtx.yml /run/video_mediamtx/mediamtx.yml || cp /home/stefan/video_streamer/tools/mediamtx/mediamtx.yml /run/video_mediamtx/mediamtx.yml'
ExecStart=/home/stefan/video_streamer/tools/mediamtx/bin/mediamtx /run/video_mediamtx/mediamtx.yml
Restart=always
RestartSec=3
MemoryMax=200M
MemorySwapMax=0
# Live preview only: it yields to the app and the USB camera's recording (2026-12-01: it took a whole core while phones reconnected).
Nice=10

[Install]
WantedBy=multi-user.target
UNIT
sudo install -m 644 /tmp/video_mediamtx.service /etc/systemd/system/video_mediamtx.service && rm /tmp/video_mediamtx.service
fi
command -v v4l2-ctl >/dev/null 2>&1 || sudo apt-get install -y v4l-utils    # the USB cameras are read by v4l2-ctl (4 buffers, not ffmpeg's ~600 MB)
sudo systemctl daemon-reload
# The Pi announces itself (_videostreamer._tcp on 9200) so phones find it on any network; avahi picks the file up by itself.
if [ -d /etc/avahi/services ]; then sudo install -m 644 ~/video_streamer/tools/pi_avahi_videostreamer.service /etc/avahi/services/videostreamer.service; else echo 'note: no avahi, phones need a typed address or the QR'; fi
if [ -e /etc/systemd/system/video_mediamtx.service ]; then sudo systemctl enable video_mediamtx >/dev/null 2>&1; [ $START = 1 ] && sudo systemctl restart video_mediamtx; fi
if [ $SDS = 1 ]; then
  sudo systemctl enable video_helper_sd >/dev/null 2>&1
  if [ $START = 1 ]; then sudo systemctl restart video_helper_sd; for i in 1 2 3 4 5 6 7 8 9 10; do [ -s ~/vs_store/state/key ] && break; sleep 1; done; fi
fi
if [ $DRV = 1 ]; then
  sudo systemctl enable video_helper_pirecord video_helper_guest >/dev/null 2>&1
  if [ $START = 1 ]; then sudo systemctl restart video_helper_pirecord video_helper_guest; for i in 1 2 3 4 5 6 7 8 9 10; do [ -s ~/vs_store/state_pirecord/key ] && [ -s ~/vs_store/state_guest/key ] && break; sleep 1; done; fi
fi
sudo systemctl enable video_streamer >/dev/null 2>&1
if [ $START = 1 ]; then sudo systemctl restart video_streamer; sleep 3; fi
echo \"helper_sd: \$(systemctl is-active video_helper_sd 2>/dev/null)  video_streamer: \$(systemctl is-active video_streamer)  mediamtx: \$(systemctl is-active video_mediamtx 2>/dev/null)  stage_lighting: \$(systemctl is-active stage_lighting)\"
"

# The mixer relay (the home network -> :8200 -> the mixer): its own small service, installed the same way every time.
if [ $START = 1 ]; then tools/pi_mixer_relay.sh || echo "warning: the mixer relay did not install (the show itself is fine)"; fi

# This Mac's helper (tools/mac_helper.sh install): the Pi learns its name and key here, so the iPad never asks for them (2026-11-24).
# <name>.local resolves on the Pi through avahi, so the Mac's changing address does not matter.
if [ $START = 1 ] && [ -s "$HOME/.video_streamer_helper/key" ]; then
  MAC_URL="http://$(scutil --get LocalHostName 2>/dev/null || hostname -s).local:9300"
  MAC_KEY="$(tr -cd 'A-Za-z0-9_-' < "$HOME/.video_streamer_helper/key")"
  sleep 3
  "$PISSH" "curl -s -m 5 -X POST -H 'Content-Type: application/json' -d '{\"url\":\"$MAC_URL\",\"key\":\"$MAC_KEY\"}' http://127.0.0.1:9200/api/mac >/dev/null && echo 'the Pi knows this Mac: $MAC_URL'" \
    || echo "note: could not tell the Pi about this Mac (it can be set in Files later)"
fi
