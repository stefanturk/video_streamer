#!/bin/bash
# Install or update the mixer relay on the Pi: http://<the Pi's Wi-Fi address>:8200 is the the mixer's own page
# (192.168.8.200, which only lives on the the rig's router side). See tools/mixer_relay.py.
# CHANGES THE PI: writes ~/video_streamer/tools/mixer_relay.py and video_mixer_relay.service, and (re)starts only that
# service. tools/pi_install.sh runs this at its end; it can also run alone (it touches nothing else).
# The Wi-Fi side also needs 8200 open in the firewall: tools/pi_nftables.conf, loaded by tools/pi_firewall.sh.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
PISSH="${PISSH:-$HOME/Desktop/Python/stage_lighting/scripts/pissh.sh}"
MIXER="${MIXER:-192.168.8.200:80}"
python3 -m py_compile "$HERE/mixer_relay.py"
SRC_B="$(base64 < "$HERE/mixer_relay.py")"
want="$(shasum -a 256 "$HERE/mixer_relay.py" | cut -d' ' -f1)"
"$PISSH" "set -e
mkdir -p ~/video_streamer/tools
echo '$SRC_B' | base64 -d > /tmp/mixer_relay.py
[ \"\$(sha256sum /tmp/mixer_relay.py | cut -d' ' -f1)\" = $want ] || { echo 'checksum mismatch'; exit 1; }
python3 -m py_compile /tmp/mixer_relay.py
mv /tmp/mixer_relay.py ~/video_streamer/tools/mixer_relay.py
cat > /tmp/video_mixer_relay.service <<'UNIT'
[Unit]
Description=Mixer relay (Wi-Fi :8200 -> mixer $MIXER)
After=network-online.target
Wants=network-online.target

[Service]
User=stefan
ExecStart=/usr/bin/python3 -u /home/stefan/video_streamer/tools/mixer_relay.py --listen 0.0.0.0:8200 --to $MIXER
Restart=always
RestartSec=3
MemoryMax=60M
Nice=5

[Install]
WantedBy=multi-user.target
UNIT
sudo install -m 644 /tmp/video_mixer_relay.service /etc/systemd/system/video_mixer_relay.service && rm /tmp/video_mixer_relay.service
sudo systemctl daemon-reload
sudo systemctl enable video_mixer_relay >/dev/null 2>&1
sudo systemctl restart video_mixer_relay
sleep 1
echo \"mixer relay: \$(systemctl is-active video_mixer_relay)\"
"
