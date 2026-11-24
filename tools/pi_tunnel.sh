#!/bin/bash
# The steezysound door's tunnel on the Pi (cloudflared). RUN THIS ON THE PI, by the owner, in a Terminal (it uses sudo; nothing here is
# automatic and Claude never runs it). Outbound only: no router change. Steps, in order (each can be run alone):
#   tools/pi_tunnel.sh install    add Cloudflare's apt source and install cloudflared
#   tools/pi_tunnel.sh login      opens a link: sign in to Cloudflare and pick steezysound.com (browser on any device)
#   tools/pi_tunnel.sh create     make the tunnel "steezysound-live" and point live.steezysound.com at it (DNS record made by Cloudflare)
#   tools/pi_tunnel.sh config     write ~/.cloudflared/config.yml from the repo's template
#   tools/pi_tunnel.sh service    install + start the cloudflared service
#   tools/pi_tunnel.sh check      read-only preflight (tunnel target, relay key file, MediaMTX, show code)
#   tools/pi_tunnel.sh stop       stop the tunnel (the public door is then unreachable; the Wi-Fi is not touched)
# The public door stays OFF on the iPad until you turn the Internet control on.
set -eu
HOST="${STEEZY_HOST:-live.steezysound.com}"
NAME="${STEEZY_TUNNEL:-steezysound-live}"
DIR="$(cd "$(dirname "$0")" && pwd)"
CF="$HOME/.cloudflared"
case "${1:-}" in
  install)
    command -v cloudflared >/dev/null && { echo "cloudflared already installed: $(cloudflared --version)"; exit 0; }
    sudo mkdir -p --mode=0755 /usr/share/keyrings
    curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg | sudo tee /usr/share/keyrings/cloudflare-main.gpg >/dev/null
    echo 'deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main' | sudo tee /etc/apt/sources.list.d/cloudflared.list >/dev/null
    sudo apt-get update && sudo apt-get install -y cloudflared
    cloudflared --version ;;
  login)
    cloudflared tunnel login        # prints a link: open it on your Mac or phone, choose steezysound.com
    ls -l "$CF/cert.pem" ;;
  create)
    cloudflared tunnel create "$NAME"
    cloudflared tunnel route dns "$NAME" "$HOST"
    cloudflared tunnel list ;;
  config)
    ID=$(cloudflared tunnel list -o json | python3 -c "import json,sys; print([t['id'] for t in json.load(sys.stdin) if t['name']=='$NAME'][0])")
    mkdir -p "$CF"
    python3 "$DIR/cloudflared/render_tunnel.py" "$ID" "$HOST" "$CF/$ID.json" "$CF/config.yml"
    chmod 600 "$CF"/*.json 2>/dev/null || true
    echo "wrote $CF/config.yml"; cat "$CF/config.yml" ;;
  service)
    python3 "$DIR/cloudflared/preflight.py" --config "$CF/config.yml" >/tmp/tunnel_pre.txt 2>&1 || true
    grep "tunnel target" /tmp/tunnel_pre.txt | grep -q "  ok " || { echo "refusing: the tunnel config is not safe"; cat /tmp/tunnel_pre.txt; exit 1; }
    sudo install -m 644 "$DIR/cloudflared/cloudflared.service" /etc/systemd/system/cloudflared.service
    sudo systemctl daemon-reload && sudo systemctl enable --now cloudflared
    sleep 3; systemctl is-active cloudflared ;;
  check)
    python3 "$DIR/cloudflared/preflight.py" ;;
  stop)
    sudo systemctl disable --now cloudflared ;;
  *) sed -n '2,13p' "$0"; exit 1 ;;
esac
