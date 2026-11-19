# Public door (steezysound.com) + bridged Wi-Fi: one design

Status: REVISED after Opus review + the owner's answers, 2026-11-18 (see 'Decisions and review outcomes' at the end, which overrides anything above it). Nothing here past "Already built" exists yet. Owner: the owner.

## Goal
Every device can **film** and **watch**, from one QR code, from anywhere:
- On the show's own network (travel router Wi-Fi, or any Wi-Fi the Pi is later bridged to): fast, offline-capable, no internet needed.
- From the internet (guests on mobile data / other Wi-Fi), with no Wi-Fi joining.
Friends only: a show password. Free to run (Cloudflare free tiers). Built so the bridged version can follow without rework.

## Non-goals
Geo-fencing (the owner dropped it). App-over-internet for the director's Android phones (they stay on the show Wi-Fi). 4K through the internet.
Router changes (the Pi is behind the travel router router, itself behind the house router: two NATs; not touched without the owner's go-ahead).

## Already built (commit 07cfd06, deployed)
`/video` chooser page (Film / Watch; password asked only off-network; the password IS the show code, checked by the Pi at /film, report, poll, whip).
Guest door never serves the code. `_ip()` trusts `CF-Connecting-IP` only from loopback. Guests are `remote` iff they arrived through the tunnel; caps 8 Wi-Fi / 4 remote (`app.guest_max_local/remote`).

## Facts proven this week
- Cloudflare TURN (free 1,000 GB/month, shared with SFU/MoQ): MediaMTX on the Pi gathers Cloudflare relay candidates from `webrtcICEServers2` by itself. A relay-only publisher on another network connected over UDP and over TLS 443; 5.1 Mbps H.264, rtt 23 ms, tiny loss. Connect takes ~8 s.
- Pi internet (house): ~70 Mbps down / 27 Mbps up. Program is 5.7-8.6 Mbps. Per-viewer WebRTC from the Pi would exhaust the uplink at ~3 viewers.
- Cloudflare's API blocks Python's default User-Agent (error 1010): send a normal one.
- Secrets live in `stage_lighting/secrets.local.json` (gitignored): `cloudflare_turn_key_id`, `cloudflare_turn_api_token` already there.

## Design

### 1. Two doors, one classification
- **Local door**: any connection that arrives directly (LAN, travel router, a bridged Wi-Fi). Plain http :80/:9200 (control room, /watch) and https :443 (guest pages). No password.
- **Public door**: `cloudflared` on the Pi, outbound only, ingress rule `live.steezysound.com` -> `https://localhost:443` (TLS door only, which already serves just the guest allow-list). The tunnel peer is 127.0.0.1, real client in `CF-Connecting-IP`.
- A guest is `remote` iff the header was trusted AND the client's public IP differs from the **Pi's own public IP** (Pi learns it with a periodic outbound probe, e.g. `https://1.1.1.1/cdn-cgi/trace`). Same public IP = same venue (a local guest who scanned the public QR) = counted as Wi-Fi guest. Media between them still goes direct on the LAN (ICE host pair), only signalling hairpins.
- Caps: Wi-Fi 8, internet 4, both settable.

### 2. The one QR
`/video` is the only thing printed. Public QR: `https://live.steezysound.com/video` (served by the Pi through the tunnel). Control room also shows the local QR `http://host.local/video` for no-internet shows. The page keeps the host it was opened on; off-network it asks the password and passes it on as `?code=`.
GitHub Pages copy of `/video` at `steezysound.com/video`: later, optional (the owner does GitHub changes himself).

### 3. Filming over the internet
Guest page (served through the tunnel, https, real Cloudflare cert) -> WHIP offer via `/join/whip` (Pi proxies to its own MediaMTX; show code + guest checks stay on the Pi). ICE: guest browser gets `iceServers` with short-lived Cloudflare TURN credentials from the Pi (new route `/api/ice`, minted with the key in secrets, cached ~1 h, never exposes the key); MediaMTX uses the same servers (`webrtcICEServers2`, minted at start and refreshed). Media: guest -> Cloudflare relay -> Pi. Engine, recorder tap, tiles, kick, Feature me unchanged because the guest still lands on the Pi's local MediaMTX.

### 4. Watching over the internet
Pi uploads its existing HLS (`/run/video_lan/hls`, 1 s segments) **once** to Cloudflare R2 (free egress); the public watch page plays it from the R2 public URL (~5 s behind). New small uploader service on the Pi (S3 API, boto-free: signed PUTs), deletes old segments, uploads the playlist last with no-cache. Only while a show/stream is on. Local viewers keep WebRTC. Optional lighter rendition for the public later.

### 5. Security (Stage 0, must precede any public exposure)
Control room bound to the LAN interface(s) only; operator PIN for control routes on the plain door; tunnel lands only on :443 (TLS door); MediaMTX public-facing publish auth is not needed because only the Pi's MediaMTX exists and the tunnel reaches only the guest allow-list; abuse tests (`test_abuse.py`) for the public routes; rate limits keyed on the forwarded IP (done); `/api/ice` rate-limited and guest-only; show code required for /api/ice.
Key facts: today MediaMTX :8889 accepts anonymous WHIP on the LAN (existing gap) -> bind WHIP to loopback and route all publishing through `/join/whip`; read side (WHEP) stays LAN.

### 6. Bridge ("Pi joins any Wi-Fi", for other use cases)
- `vsapp/wifi.py`: thin wrapper over `nmcli` (list, add, remove, status, set priority), fakeable for tests. Control-room "Wi-Fi" sheet: pick/add a network, shows status. NetworkManager autoconnects saved networks by priority; wired stays default route (metric) so the Pi keeps its lights/SSH path.
- Addresses recomputed per request (not once at startup): `net.local_ips()` without the 192.168.8.1 probe; join/watch/video URLs follow current interfaces; TLS cert SANs regenerate when an IP appears (or serve by name).
- Names on arbitrary networks: `video.local` via avahi (mDNS) as zero-config alias; the on-screen QR always carries the current IP so it works without any name.
- Android app: server address becomes an ordered list with fallback (host.local, last-good IP, typed); unchanged default.
- Checks: warn when the Pi cannot reach back a phone (client isolation); ICE interface list already includes wlan0 (make it dynamic).
- Guests on any bridged network count as Wi-Fi guests automatically (no tunnel header).

### 7. Money and limits
Free: Cloudflare Tunnel, TURN 1,000 GB/month (worst case 4 guests x 2 h ~ 18-36 GB), R2 free tier (10 GB storage, free egress, ops allowances cover ~hundreds of viewer-hours). Billing alert at 800 GB set by the owner in the dashboard. Failure mode if free route breaks: public door off, local door unchanged.

## Testability
| Piece | How tested | Needs the owner / hardware |
|---|---|---|
| classification, caps, header trust, same-public-IP rule | unit + server tests (done for most) | no |
| `/api/ice` minting | unit with a fake Cloudflare endpoint | no (real key already present) |
| R2 uploader | unit with a local fake S3 + segment fixtures | R2 bucket + token for a live run |
| wifi.py / nmcli | unit with a fake `nmcli` | the Pi actually joining a real Wi-Fi |
| per-request addresses, cert SANs, mDNS names | unit | avahi on the Pi (install) |
| tunnel config (cloudflared) | generate + validate the YAML | Cloudflare account steps + DNS move |
| control-room binding, PIN | server tests | no |
| end to end public film/watch | Playwright with relay-only ICE (as done) | phone on mobile data |
| venue Wi-Fi isolation | warn logic unit-tested | a real isolating network |

## Stages
0. Security hardening (above). Local, testable, deployable.
1. Addresses per request + wifi.py + Wi-Fi sheet (bridge groundwork, harmless if unused).
2. `/api/ice` + MediaMTX TURN config + same-public-IP classification.
3. R2 HLS uploader + public watch page.
4. Tunnel: cloudflared unit + config + preflight (needs the owner: Cloudflare account, DNS move, `live.` hostname).
5. Dress rehearsal: guest on mobile data films, another watches; tunnel drop; UDP blocked; thin uplink.

## Autonomy boundaries when building
May: write code and tests, run the suite, commit locally, deploy to the Pi when the owner says "deploy", run read-only checks.
May not: touch the router, DNS or any account, push to GitHub, make other outward changes, rotate secrets, change Pi networking without a go-ahead.
Final: Opus reviews the whole diff before the first public exposure.

## Open questions for the reviewer
Is the same-public-IP rule sound (CGNAT, two NATs, shared venue IPs)? Is serving the guest pages through a tunnel with a Cloudflare TURN relay secure enough for friends-only? Does R2 HLS handle our 1 s segments cost/ops-wise? Is `/api/ice` safe to expose? What breaks when the Pi has two interfaces (eth0 + wlan0) for ICE, SSL SANs, and the lights? Is the order right, and is anything over-built?

## Decisions and review outcomes (override the sections above)
the owner's answers: watching = hidden per-show link (no password lock); password stays **ilovetone** plus a lockout; uploads from the internet = small quota; R2: **look for a no-card option first**.

**Blockers from the Opus review (Stage 0, before any tunnel):**
- B1: a request that came through the tunnel needs a NON-EMPTY code, whatever the on/off setting (`film_code_ok` today accepts anything when no code is set, app.py:1106). Turning the public door on forces a code.
- B2: no public watching until it exists as designed: tunnel requests to `/program/*`, `/watch`, `/vendor/program.js` are refused for now (a public viewer would pull 6-8 Mbps from the Pi each).
- B3: a shared wrong-code lockout (30 wrong in a minute -> every code check fails for 5 min, control room alert), code length capped at 64, rate limit on `/film/upload/status`.

**Design changes:**
- Same-public-IP rule DROPPED. Everyone arriving through the tunnel is `remote` (4 seats). Simpler and safe.
- TURN credentials: one per admitted guest (only after `guest_ok`), valid for the whole show, never refreshed mid-show (changing `webrtcICEServers2` restarts MediaMTX WebRTC and drops every guest), revoked on leave/kick, with an automatic public-door-off at 800 GB used. Cloudflare key lives in its own 0600 file on the Pi (TURN-scoped token), not in stage_lighting's secrets. `/api/ice` is guest-only and rate-limited.
- MediaMTX: no loopback-only WHIP listener (one `webrtcAddress`). Use `authInternalUsers`: publish only from 127.0.0.1/32, read from anyone.
- `/video` builds https links off the show network (it kept `http://` before); the code moves from the query string to a cookie after the first visit. `/api/addresses` through the tunnel returns relative paths only (no LAN IPs, no `filming` flag).
- The plain ports (:80, :9200) refuse any request carrying `CF-Ray` / `CF-Connecting-IP` (403), and preflight checks the cloudflared ingress target is :443.
- Uploads over the tunnel: small quota (500 MB per guest, a few per show), nothing larger.
- Unproven: whether a local guest who came in via the tunnel keeps media on the LAN (mDNS candidates, two NATs) or falls back to the TURN relay (costs uplink + quota). Test before relying on it.
- Public watching: R2 probably needs a card on file (not confirmed; Cloudflare may ask at first bucket). No-card option = Cloudflare Realtime SFU in the same free 1,000 GB pool as TURN (Pi pushes once, viewers pull from Cloudflare), but it is Cloudflare's session API (needs a small Worker shim for WHIP/WHEP) and is untested. **Public watching moves to the end and is optional; filming first.** If R2: copy segments aside (the Pi keeps only ~6 s), own playlist, custom domain, bucket CORS, CSP `media-src` for the host.
- Bridge: separate track AFTER the public door. Refuse a Wi-Fi network on the same subnet as eth0; pin metrics (eth0 100, wlan0 600), loose rp_filter; nftables policy on wlan0 (allow 443, /watch, 8889, 8189/udp, 5353; deny lights :9000, SSH, :9200, :80 control); add IPs to the cert without replacing it; Wi-Fi changes only behind the control-room PIN (`_pin_denied`, server.py:61); nmcli args as a list, SSIDs validated. Dropped as YAGNI for now: Android fallback list, avahi, GitHub Pages copy, per-IP cert regeneration.

**Stages (final):** 0 security (B1-B3, CF-header rejection on plain ports, authInternalUsers, PIN-gated Wi-Fi later) -> 2 `/api/ice` per-guest credentials + kill switch -> 4 tunnel (human checkpoint) -> 5 rehearsal -> 3 public watch (optional) -> bridge track.
**Added tests:** a table test over TLS_GET/TLS_POST that fails when a route is not classified public / needs-code / needs-code+guest; tunnel + empty code = 403; shared lockout; SigV4 test vectors if R2; fake nmcli incl. same-subnet case; MediaMTX auth config run against the real binary on the Mac.
**Human checkpoints:** Cloudflare account/DNS/R2/tokens, Pi network or firewall changes, the first MediaMTX config change on the Pi, first tunnel-up.

### Public door master switch (the owner, 2026-11-18)
An on/off switch on the iPad (control room, next to the guests switch): **Public (steezysound)**. Local and bridged access are never affected and are always open.
- `app.s["public_open"]`, saved in settings, **default OFF** (safe: nothing is reachable from the internet until he turns it on). Turning it on also forces a non-empty show code (B1).
- Enforced on the server, not in the page: every request that arrives through the tunnel (`_via_tunnel()`) gets 503 `{"closed": true}` while it is off, for every route including `/video`, `/film`, report, poll, whip, uploads, `/api/ice`. Direct (Wi-Fi, bridged) requests ignore the switch.
- Turning it off acts immediately: remote guests are removed (their angles undefined, kept-out and recording handled as a guest leave), their TURN credentials revoked, the iPad shows "Public: off" and how many internet guests were dropped. The tunnel process may keep running; it can reach nothing.
- The iPad shows the state plainly (Public on/off, internet guests n/4, TURN usage), and the control room still works with the internet down.
- Tests: off -> tunnel request 503 on every TLS route (covered by the route-table test), direct request unaffected; on/off persists; turning off drops remote guests only; default off on a fresh settings file; switch is PIN-gated like other control routes.
