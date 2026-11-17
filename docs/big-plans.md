# Big plans (design notes, nothing here is built yet)

Written overnight 2026-11-16 for the owner. Each section says what is wanted, what is already true, and the order I would do it in.

## 1. Real names: `steezysound.com/film` and `/watch` (plus Band Ad.com and host.local)

**Wanted:** `https://steezysound.com/film` to join the crew with a phone, `https://steezysound.com/watch` to watch. Same for
Band Ad.com. The local `host.local` keeps working with no internet.

**What 0.20 already gives:** the pages are `/film` and `/watch`, the old `/join` redirects, and the server picks pages by
path only (it does not care what host name you used). So the names are a DNS + certificate job, not a rewrite.

### Option A: the names point at the Pi's LAN address (recommended first step)
- Public DNS A records `film.steezysound.com`-style (or the bare name) -> the Pi's LAN IP (e.g. 192.168.8.161).
- Works only for phones on the party Wi-Fi (that is the point: the camera needs the local network anyway).
- **Certificate:** one Let's Encrypt cert for all names using the **DNS-01** challenge, so the Pi never needs to be reachable
  from the internet. Renew with a script on the **Mac** (or any machine that holds the DNS API token) and copy
  `fullchain.pem` + `privkey.pem` to the Pi; the Pi never holds the DNS token.
- The https server picks the certificate by the name asked (SNI): the real cert for the public names, the existing
  self-signed one for `host.local` and the bare IP. (Python: `SSLContext.sni_callback`.)
- The QR code on the iPad shows the public name, so phones get a normal padlock and **no certificate warning**.
- **Risks to check first:** (1) some venue routers block "DNS rebinding" (a public name answering with a private IP) and
  silently drop the answer; keep the self-signed `host.local` link as the fallback and print both; (2) the Pi's address must
  not change: ask before adding a **DHCP reservation** on the router (needs your OK).

### Option B: people off the Wi-Fi (later, bigger)
- A small cloud relay (or a tunnel such as Cloudflare Tunnel / Tailscale Funnel) in front of **`/film` and `/watch` only**.
- The video itself is WebRTC to the Pi, so a relay also needs a TURN server for phones on mobile data. That is a real
  project (cost, latency, abuse). Do option A, use it for a few shows, and only then decide.

### Several names at once
- Any number of names can point at the same Pi. One certificate can list them all (SANs). No per-name code.
- If the names should look different (Band Ad.com vs steezysound.com branding), the page can read `location.hostname`.

## 2. Security if anything is ever reachable from the internet

**Rule 1: the control room never has a public name.** `/`, `/state`, `/api/*` (cameras, settings, **purge recordings**)
stay on the LAN. In 0.20 the guests' https door already serves only the guest pages (see the table), so exposing that
door is a far smaller step than exposing the whole server. Before going public, also bind the control room to the LAN
address only (today it listens on every address).

**Rule 2: a way to keep strangers out.** Today anyone on the Wi-Fi who opens `/film` can add a camera (max 4, limits
below). Public names make that "anyone on the internet". Before option B: a **show code** (the QR carries
`/film?code=XXXX`, the server checks it on report/poll/whip, rotate per show) and a switch on the iPad "guests: open /
code only / closed".

**Rule 3: keep the secrets off the Pi.** The DNS API token stays on the Mac. The stage_lighting secrets are separate and
must be **rotated** (see section 4).

### What each route exposes (0.20)

| Door | Route | Who can call it | Risk if abused | Guard |
|---|---|---|---|---|
| guests (https) | GET `/film`, `/watch`, `/vendor/*`, `/program/*`, `/api/addresses`, `/health` | anyone on the network | read-only; program video is public by design | allow-list, nosniff, CSP |
| guests (https) | POST `/api/phone/report` and `/poll` | guest ids only (`guest-xxxx`, `guest:true`) | fake guests (max 4), name text | id check -> 403 for real-phone ids, name stripped to 24 chars, 240/min per address |
| guests (https) | POST `/api/phone/snapshot` | guest ids only | big/odd images | 400 KB cap, JPEG magic check, 120/min per address |
| guests (https) | POST `/join/whip` | a guest already in the show | CPU load from many offers | guest must exist, 32 KB cap, 10/min per address, kicks the old session |
| guests (https) | POST `/join/leave` | a guest id | removes that guest | guest ids only; a phone id cannot be removed |
| guests (https) | everything else (`/`, `/state`, `/source`, `/snapshot`, every `/api/*` control route) | nobody | n/a | 404 |
| LAN (http :9200 / :80) | the control room and all control routes | anyone on the LAN | **can cut cameras, change the band, purge recordings** | LAN only; add an operator PIN before any wider exposure |
| LAN | `/api/phone/*` from the real phones | anyone on the LAN | impersonating a phone | same trust as the LAN; fine for now |
| localhost | MediaMTX API `:9997` | this machine only | kicks sessions | bound to 127.0.0.1 |
| MediaMTX | WebRTC `:8889`, UDP `:8189` | whoever can reach it | publish to `guest-*` paths | only `guest-*` publishers accepted; read side is public program |

Known leftovers (not done): no operator PIN on the control room; the plain-http side is open to everyone on the LAN;
guest recordings are not kept (no `record: yes` yet), so there is nothing to delete or protect; no log of who joined.

## 3. The visitor's Android that cannot reach the Mac show

One phone (192.168.68.64) on the same Wi-Fi never produced a single connection attempt to :9200/:9443 although the Mac
could ping it. Ideas in order:
1. Get Chrome's exact error: open `https://<mac>:9443/film`, read the page text (`ERR_...`).
2. Chrome **HTTPS-First / Always use secure connections** upgrades `http://` and may fail on the self-signed cert.
3. A QR scanner's built-in browser (blocks self-signed / local addresses). Try pasting the link in Chrome itself.
4. Android "private DNS" or a VPN/work profile routing local traffic elsewhere; Wi-Fi **client isolation** if it was on a
   guest network.
With a real certificate (section 1, option A) causes 2 and 3 mostly disappear.

## 4. Things only you can do

- **Deploy to the Pi** (0.19c + 0.20): check port 443 is free (read-only), run `tools/pi_install.sh` once. Needs you awake.
- **Rotate the stage_lighting secrets** (deploy token, Govee key, router password) that leaked into chat earlier.
- **Charge the phones.** At 23:30 the 7a and 8a were at about 10% and not charging (the 8a sits on a wireless charger but
  was too hot to charge). The app closes recordings cleanly at 2%, so files should be fine, but check them
  (`tools/check_recording.sh`) before trusting them.
