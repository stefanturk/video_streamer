# Steezysound public door: what you do tonight, and what happens next

Written 2026-11-24. The code is all built and tested on the Mac (commits since `08b358c`); **nothing is on the Pi yet** and nothing
touches Cloudflare until you do the steps below. The door stays **off** on the iPad until you turn the Internet control on.

## What is already done (for reference)
- Each admitted internet guest gets their own Cloudflare relay credentials (`/api/ice`), revoked when they leave, are kicked or the door closes.
- The relay's monthly use is estimated (8 Mbps per guest); at 800 GB the door closes itself until next month. The Stream menu shows it.
- MediaMTX only lets this Pi publish video (a phone on the Wi-Fi can no longer go straight at :8889). It gets the relay servers at start.
- `tools/pi_tunnel.sh` + `tools/cloudflared/` set up the tunnel; its preflight refuses any target except `https://localhost:443`.

## Your part (about 30 minutes)

### 1. Cloudflare account (in the browser)
1. Is `steezysound.com` already **on Cloudflare** (its nameservers are Cloudflare's)? If not: add the site in Cloudflare, let it import the
   records, **check MX/email and any website records are all there before changing the nameservers at your registrar** (a missed MX record
   breaks email). Then change the nameservers and wait until Cloudflare says Active.
   - If you'd rather not move the whole domain: tell me, and we use a different name you do move (the tunnel only needs one hostname).
2. The TURN key already exists (it is in `stage_lighting/secrets.local.json` as `cloudflare_turn_key_id` / `cloudflare_turn_api_token`).
   A TURN key can only hand out relay credentials, nothing else, so it is safe to keep on the Pi.
3. In Cloudflare, add a usage/billing notification if it offers one for Realtime/TURN (free is 1,000 GB a month; the Pi's own cap is 800 GB).

### 2. On the Pi (a Terminal on the Pi, or `ssh` from the Mac; these use sudo so I cannot run them)
```
cd ~/video_streamer            # after I deploy (see "Then" below) the scripts are here
tools/pi_tunnel.sh install     # adds Cloudflare's apt source, installs cloudflared
tools/pi_tunnel.sh login       # prints a link: open it on the Mac, pick steezysound.com
tools/pi_tunnel.sh create      # makes the tunnel "steezysound-live" and the DNS name live.steezysound.com
tools/pi_tunnel.sh config      # writes ~/.cloudflared/config.yml (look at it: one https://localhost:443 target)
```
3. The relay key file on the Pi (private, owner-only). On the Mac, copy the two values, then on the Pi:
```
mkdir -p ~/.config/video_streamer && chmod 700 ~/.config/video_streamer
cat > ~/.config/video_streamer/cloudflare_turn.json      # paste: {"cloudflare_turn_key_id": "...", "cloudflare_turn_api_token": "..."}  then Ctrl-D
chmod 600 ~/.config/video_streamer/cloudflare_turn.json
```
4. Do **not** start the tunnel yet. Tell me: **"deploy"**.

## Then (me, on your go-ahead only)
1. `tools/pi_install.sh --sd-storage` (new code + the MediaMTX unit that renders the relay config), restart MediaMTX.
2. `tools/pi_tunnel.sh check` should print four `ok` lines. I fix anything it flags.
3. You run `tools/pi_tunnel.sh service` (starts the tunnel; it refuses an unsafe config).

## The rehearsal (you, with a phone on mobile data, Wi-Fi OFF)
| Do | Good looks like |
|---|---|
| iPad: Stream menu -> Internet -> "With the code" (asks your PIN) | "Internet relay this month: about 0 of 800 GB" shows under it |
| Phone on mobile data: open `https://live.steezysound.com/video`, type the code, Film | tile appears, picture within ~10 s (the first connect takes ~8 s) |
| Feature me | the picture reaches the TVs; the iPad's relay line shows 1 guest using it |
| Turn the phone's Wi-Fi on while filming | it keeps going or reconnects (it may now go direct) |
| iPad: Internet -> Off | the guest's tile goes at once; Wi-Fi guests and phones are not touched |
| `tools/pi_tunnel.sh stop` while a guest is in | their tile goes after ~10 s; the show carries on |
| A friend's phone on a guest Wi-Fi/hotspot that blocks UDP | still connects (relay over TLS 443) |

Unknown until this runs: whether a guest standing **in the venue** who scans the public QR stays on the LAN (good) or goes through the relay
(uses quota and your uplink). Try it once with a phone on the show Wi-Fi opening the public link.

## Good to know
- The tunnel is **locally managed** (its rules are the file `~/.cloudflared/config.yml`). Don't add hostnames to it in the Cloudflare dashboard: that would bypass the checked config.
- The 800 GB cap is our own estimate (guests x 8 Mbps). Cloudflare's own usage and your notification are the real backstop, especially if you ever set Internet to "open, no code".

## If something is wrong
- Internet guests can't connect: `tools/pi_tunnel.sh check`; `systemctl status cloudflared video_mediamtx`; `journalctl -u cloudflared -n 40`.
- The relay key was typed wrong: the line under the Internet control says "No Cloudflare relay key on this Pi".
- MediaMTX's relay logins last 24 h. If the Pi has been up for more than a day before a public show: `sudo systemctl restart video_mediamtx`
  (no guests should be connected; it drops them).
- Panic button: iPad Internet -> Off, or `tools/pi_tunnel.sh stop`. Neither touches the Wi-Fi or bridged networks.
