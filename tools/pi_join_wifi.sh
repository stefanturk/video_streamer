#!/bin/bash
# Turn on the Pi's Wi-Fi and join a network, keeping the wired link as the Pi's way to the internet and the lights.
# Run it yourself from the Mac while the Mac is on the the rig's router Wi-Fi. You type the Pi's password once (for sudo); nothing else is asked.
#
#   tools/pi_join_wifi.sh            joins the home network; its password is read from stage_lighting/secrets.local.json ("HomeNet_password")
#   tools/pi_join_wifi.sh Other pw   joins another network, password given on the command line
#
# What it does on the Pi: sets the Wi-Fi country (US), unblocks the radio, adds a saved NetworkManager connection (autoconnect, and never the
# default route, so eth0 stays the way out), brings it up, then prints the Pi's addresses. Undo: sudo nmcli connection delete the home network
#
# Wi-Fi power save is always off: on the Pi's Broadcom radio it bunches up packets, which makes live video to Wi-Fi viewers stutter.
#   PREFER_BSSID=b0:19:21:e5:b9:4b tools/pi_join_wifi.sh
# also adds "<SSID>-main", pinned to that one mesh unit and tried first; the plain profile stays as the fallback to any unit.
# Why: on 2026-12-03 the house mesh put the Pi on a satellite unit after a reboot and every Wi-Fi viewer's picture broke up
# (0 "reader is too slow" before, 722 an hour after). The router's own bridge is pinned to the same main unit.
set -eu
PREFER_BSSID="${PREFER_BSSID:-}"
SECRETS="$HOME/Desktop/Python/stage_lighting/secrets.local.json"
SSID="${1:-the home network}"
PSK="${2:-$(jq -r '.HomeNet_password // empty' "$SECRETS")}"
[ -n "$PSK" ] || { echo "No password: add \"HomeNet_password\": \"...\" to $SECRETS first." >&2; exit 1; }
PI="${PI:-stefan@192.168.8.161}"
SSID_B="$(printf '%s' "$SSID" | base64)"
PSK_B="$(printf '%s' "$PSK" | base64)"
ssh -t "$PI" "set -e
S=\$(echo '$SSID_B' | base64 -d); P=\$(echo '$PSK_B' | base64 -d)
sudo raspi-config nonint do_wifi_country US || true
sudo rfkill unblock wifi || true
sudo nmcli radio wifi on
sleep 3
sudo nmcli connection delete \"\$S\" >/dev/null 2>&1 || true
sudo nmcli connection add type wifi ifname wlan0 con-name \"\$S\" ssid \"\$S\" wifi-sec.key-mgmt wpa-psk wifi-sec.psk \"\$P\" \\
     ipv4.never-default yes ipv6.method disabled connection.autoconnect yes connection.autoconnect-priority 10 \\
     802-11-wireless.powersave 2 >/dev/null
sudo nmcli connection delete \"\$S-main\" >/dev/null 2>&1 || true
if [ -n '$PREFER_BSSID' ]; then
  sudo nmcli connection clone \"\$S\" \"\$S-main\" >/dev/null
  sudo nmcli connection modify \"\$S-main\" 802-11-wireless.bssid '$PREFER_BSSID' connection.autoconnect-priority 20
  sudo nmcli connection up \"\$S-main\" ifname wlan0 || sudo nmcli connection up \"\$S\" ifname wlan0
else
  sudo nmcli connection up \"\$S\" ifname wlan0
fi
sleep 4
echo; ip -br addr show wlan0; ip -br addr show eth0; echo; ip route"
