#!/bin/bash
# Put the Wi-Fi-side firewall on the Pi. Run it yourself from the Mac's Terminal (it asks for the Pi's password once, for sudo).
#   tools/pi_firewall.sh            test tools/pi_nftables.conf for 90 s; type  keep  to make it permanent, anything else (or nothing) undoes it
#   tools/pi_firewall.sh remove     take it off again (works from the home network too, through the router hop)
# Only wlan0 (the home network etc.) is filtered; the wired the rig's router side is never touched, so this can't lock you out of the Pi.
set -eu
HERE="$(cd "$(dirname "$0")" && pwd)"
PI="${PI:-stefan@192.168.8.161}"
PISSH="${PISSH:-$HOME/Desktop/Python/stage_lighting/scripts/pissh.sh}"
# On the the rig's router Wi-Fi the Pi's wired address answers directly; from the home network go through the router hop
# (pissh.sh). The hop has no terminal, which is fine: sudo needs no password on the Pi and "read" still reads the answer.
on_pi() {
  if nc -z -G 3 "${PI#*@}" 22 >/dev/null 2>&1; then ssh -t "$PI" "$1"; else "$PISSH" "$1"; fi
}
if [ "${1:-}" = "remove" ]; then
  on_pi "sudo /usr/sbin/nft delete table inet vs_wifi_guard 2>/dev/null || true; sudo rm -f /etc/nftables.d/vs_wifi_guard.nft; echo removed; sudo /usr/sbin/nft list tables"
  exit 0
fi
CONF_B="$(base64 < "$HERE/pi_nftables.conf")"
on_pi "set -e
NFT=/usr/sbin/nft
[ -x \$NFT ] || sudo apt-get install -y nftables
echo '$CONF_B' | base64 -d > /tmp/vs_wifi_guard.nft
sudo \$NFT -c -f /tmp/vs_wifi_guard.nft || { echo 'ruleset rejected by nft: nothing was loaded'; exit 1; }
echo 'syntax ok'
sudo systemctl reset-failed vs-fw-undo.timer vs-fw-undo.service 2>/dev/null || true
sudo systemctl stop vs-fw-undo.timer 2>/dev/null || true
sudo systemd-run --quiet --unit=vs-fw-undo --on-active=90 \$NFT delete table inet vs_wifi_guard
sudo \$NFT -f /tmp/vs_wifi_guard.nft
echo; sudo \$NFT list table inet vs_wifi_guard; echo
echo 'Loaded for a 90 second test: it undoes itself unless you type keep.'
if read -r -t 80 -p 'Type keep to make it permanent (anything else undoes it): ' A && [ \"\$A\" = keep ]; then
  sudo systemctl stop vs-fw-undo.timer
  sudo mkdir -p /etc/nftables.d
  sudo install -m 644 /tmp/vs_wifi_guard.nft /etc/nftables.d/vs_wifi_guard.nft
  sudo grep -q 'nftables.d' /etc/nftables.conf 2>/dev/null || echo 'include \"/etc/nftables.d/*.nft\"' | sudo tee -a /etc/nftables.conf >/dev/null
  sudo \$NFT -c -f /etc/nftables.conf || { echo '/etc/nftables.conf rejected: not made permanent'; exit 1; }
  sudo systemctl enable --now nftables
  systemctl is-enabled nftables >/dev/null && echo 'kept: it is loaded and will load at boot.' || { echo 'could not enable nftables'; exit 1; }
else
  sudo \$NFT delete table inet vs_wifi_guard 2>/dev/null || true
  sudo systemctl stop vs-fw-undo.timer 2>/dev/null || true
  sudo rm -f /etc/nftables.d/vs_wifi_guard.nft
  echo 'undone: no firewall.'
fi
rm -f /tmp/vs_wifi_guard.nft"
