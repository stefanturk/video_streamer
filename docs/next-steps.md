# Next steps (written 2026-11-16, after Release 0.15b)

## Where we are
- Milestone 1 (dumb end-to-end MVP) and most of Milestone 2 are done and pushed:
  - Director, on-demand streaming, HLS `/watch`, the iPad control room (0.14a-d);
  - the live tile photo ladder (0.15a);
  - soak-tested Director fixes (0.15b).
- Phone APK 0.15 is built (`dist/videostreamer-debug.apk`) but **not installed on any phone yet**.
- Soak, 10 min with 8 sim phones:
  - taps: median 0.51 s;
  - auto cuts: median 0.07 s late;
  - at most 3 phones streaming;
  - no leaks or tracebacks.
- Run it again with `python3 tools/soak.py --minutes 10`.

## What the read-only Pi check found (`tools/pi_preflight.sh`, 11:11 today)
| | |
|---|---|
| Machine | Pi 4 Model B, **2 GB RAM** (1.6 GB free), Debian 12 bookworm, Python 3.11, 25 GB free disk, 36 °C, never throttled |
| ffmpeg | **not installed** (Debian's ffmpeg package includes libsrt, so `apt install ffmpeg` should be enough) |
| mpv | **not installed** |
| HDMI | both ports present (KMS driver on), nothing plugged in right now |
| Ports in use | TCP 22 and 9000 (stage_lighting), plus some UDP. host.local's HTTP 9200 and SRT UDP 9100+ are free |
| nginx / dnsmasq on the Pi | not running (host.local is served by the GL.iNet router) |
| Network | wired only: eth0 192.168.8.161. wlan0 is off |
| video_streamer | not installed |

## Step 1: Pi install (OK'd 2026-11-16; progress below)
- Done:
  - `apt install ffmpeg mpv` (ffmpeg 5.1 with SRT, mpv 0.35);
  - the code copied with `tools/pi_install.sh --sim --no-start`.
- 10-min soak on the Pi:
  - taps median 0.76 s (worst 1.02 s);
  - auto cuts median 0.07 s late;
  - at most 3 phones streaming;
  - the lights stayed at about 15% CPU, 39 °C, never throttled.
- The soak flagged memory (78 → 156 MB). Cause: glibc's per-thread malloc pools, not a Python leak.
  - With `MALLOC_ARENA_MAX=2` it held flat at 95-130 MB for 15 min.
  - The unit sets that, plus `MemoryMax=500M` as a backstop for the lights.
  - Lesson: any test run on the Pi goes under a memory cap (`systemd-run --scope -p MemoryMax=...`). An uncapped
    tracemalloc run reached 1.3 GB before I stopped it; the lights were unaffected.
- **Live since 12:16:** `video_streamer.service` is enabled and running on the Pi at `http://192.168.8.161:9200`.
  - The band is set to Band AeBungus.
  - Idle use: 22 MB, about 2% CPU.
- Update it any time with `tools/pi_install.sh` (it never touches stage_lighting).
- **Names live (OK'd 2026-11-16):** the router's `/etc/dnsmasq.conf` has `address=/host.local/192.168.8.161` and
  `address=/watch.lan/192.168.8.161` (backup: `/etc/dnsmasq.conf.bak-videolan`). The Pi answers on port 80 directly
  (`--also-port 80`, `CAP_NET_BIND_SERVICE`), so video never goes through the router. `http://watch.lan` opens the
  watch page. A router firmware update wipes these two lines: add them back after any wipe.
I'd do these in order and stop at the first surprise:
1. `sudo apt install ffmpeg mpv`.
   - This needs internet on the Pi. If the Pi has none, I'll bring the .debs from the Mac.
   - Then check: `ffmpeg -protocols | grep srt`.
2. Copy the repo to `~/video_streamer`, Python files only (vsapp, vsswitch, tools). It uses the same safe scp + checksum
   pattern as `pideploy.sh`.
3. Add a systemd unit `video_streamer.service`:
   - `python3 -m vsapp --port 9200 --srt-base 9100 --hdmi pi --lights http://127.0.0.1:9000/state`;
   - `Nice=5`, so the lights always win the CPU;
   - `Restart=always`, logs to the journal.
4. Smoke test: run with `--sim` for 10 minutes and watch the lights' CPU and timing.
   - The Pi only copies video (no re-encode), so expect it to be light.
5. `host.local` / `watch.lan` names: these go on the router (dnsmasq + nginx vhost, like host.local). That touches
   the router config, so I'll ask separately. Until then, use `http://192.168.8.161:9200`.

## Step 2: first real test, phones → Pi → TV (needs you, phones, a TV on the Pi's HDMI)
- Phones join the party-machine Wi-Fi and install APK 0.15.
- Point the phones at `http://192.168.8.161:9200`.
- Follow `docs/test-tonight.md`, with the Pi in place of the Mac.
- Measure:
  - stopwatch latency on HDMI;
  - phone heat after 15 min;
  - 4K + 1080p at the same time on the 7a/8a.

## Step 3: polish after the real test
- Fix whatever the real test shows (first priority).
- The iPad control room: adjust it to exactly how you want it after you've used it with real phones.

## Answered: the logo never locks you out (0.15c)
- the owner: "I'm the controller", and it should work like Auto Dim in the lights.
- Auto and Smart show the logo by themselves when it goes quiet. Manual never does: the camera you picked stays on.
  (0.17b removed the separate "Auto logo" switch: the owner, "just make that part of auto and smarts behavior".)
- A tap on a camera always wins. Under the logo it shows at once, and the logo comes back one interval later if it is still quiet.
- Tapping the Logo tile puts the logo on until you tap a camera (the band choice is on its ⚙).

## Nice-to-haves (unchanged order)
1. Mixer audio to TVs (stage_lighting tap: needs OK).
2. Lower web latency (LL-HLS/WebRTC).
3. Smart zoom.
4. Phone crop/hold-to-zoom.
5. Priority button.
6. Stream-out.
7. QR codes.
