# video_streamer

Native Android (Kotlin) app: records 4K to the phone and, at the same time, sends an independent 720p SRT stream to a switcher.
Design: `docs/superpowers/specs/`. Plan: `docs/superpowers/plans/`.

| Do this | Command |
|---|---|
| Build the APK (Docker) | `./build_android.sh` -> `dist/videostreamer-debug.apk` |
| Run unit tests (Docker) | `./build_android.sh test` |
| Install + launch on the phone | `./install.sh` (wireless adb; finds the phone by mDNS) |
| Screenshot the phone | `tools/phone.sh shot /tmp/p.png` |
| Tap a button by its text | `tools/phone.sh tap "Record"` |
| App log lines | `tools/phone.sh logs` |
| Pull all recordings from a phone, auto-repair broken ones | `ANDROID_SERIAL=ip:port tools/pull_recordings.sh [dir]` |
| Repair one unfinished recording by hand | `tools/repair_recording.py crashed.mp4 --ref good.mp4` |
| Switcher tests (Python, needs ffmpeg) | `python3 -W ignore -m unittest vsswitch.tests.test_core vsswitch.tests.test_ts` |
| Switch between phones (Mac, via Docker SRT) | `python3 -m vsswitch.run --docker --src horns=9000 --src wide=9001 --hold 6 \| ffplay -fflags nobuffer -i -` |
| End-to-end switcher check, no phones (fake SRT phones in Docker, one starts late) | `tools/switcher_demo.sh` |
| Switcher dev run on files | `python3 -m vsswitch.run --file a=red.ts --file b=blue.ts --hold 3 > out.ts` |

Needs: Docker Desktop (8 GB+ memory), adb with the phone paired (Settings -> Developer options -> Wireless debugging -> Pair device with pairing code, then `adb pair ip:port code`).

## host.local: the control room and the show (`vsapp/`)
The app on the Pi (or the Mac) that receives every phone, cuts between them and serves the pages. Python standard library only.

| Page | What it is |
|---|---|
| `http://host.local/` (Mac: `http://localhost:9200/`) | The control room (iPad): tiles, Start show, Auto / Smart / Manual, ready check, show report |
| `http://host.local/watch` | The program in any browser (WebRTC about 0.5 s behind, HLS fallback) |
| `https://host.local/film` | Guests film from a link (self-signed https; `/join` still redirects here). A QR code is on the Stream sheet |

| Do this | Command |
|---|---|
| Run the whole thing on the Mac with real phones (SRT in Docker, MediaMTX, https film link) | `tools/mac_show.sh` |
| The Mac app (Steezy Studio installs it): your Pi or this Mac, no Terminal or Docker; data in `~/Library/Application Support/Video Streamer` (put band folders in its `assets/`), log `~/Library/Logs/video_streamer.log` | `./make_app.sh`, see `mac/launcher.py` |
| Run it with fake phones, nothing else needed | `python3 -m vsapp --sim --port 9301` |
| Pi tests | `python3 -m pytest -q vsapp` |
| Phone app tests | `./build_android.sh test` |
| 10-minute soak with 8 fake phones | `python3 tools/soak.py --minutes 10` |
| Browser checks (headless Chrome, fake camera; need `tools/mac_show.sh` running) | `python3 tools/film_test.py`, `tools/coexist_test.py`, `tools/film_reconnect_test.py` |
| Read-only look at the Pi before a deploy | `tools/pi_preflight.sh` |
| Deploy to the Pi (restarts only video_streamer and video_mediamtx) | `tools/pi_install.sh`, steps in `docs/pi-deploy-0.20.md` |
| From HomeNet (the house Wi-Fi): lights `http://192.168.68.53:9000`, mixer `http://192.168.68.53:8200` (the Pi relays it to 192.168.8.200) | relay: `tools/pi_mixer_relay.sh`; firewall: `tools/pi_firewall.sh` (type keep), check with `tools/pi_firewall_check.sh` |

Keys in the control room: 1-9 cut to that camera, B back, L logo now, M / A / S manual / auto / smart.
More: `docs/ideas.md` (what else would help), `docs/big-plans.md` (real domains, security and what each route exposes),
`docs/overnight-0.20.md` (what 0.20 changed and how it was checked).

## Notes
- The Docker image is `linux/amd64` (Google ships no linux-arm64 aapt2). Gradle cache lives in the `videostreamer-gradle` Docker volume.
- Gradle comes from the image (pinned 8.10.2); no wrapper jar is committed.

## Switcher (`vsswitch/`)
Receives each phone's SRT stream with an `ffmpeg -c copy` listener (restarted when a phone drops, so late or reconnecting phones just join),
cuts to another *live* angle every `--hold` seconds **only at a keyframe**, and rewrites timestamps so the output is one continuous MPEG-TS. No re-encoding.
A source counts as live if it sent video in the last 2 s; a dead angle is never cut to, and if the current one dies the switcher moves on at the next keyframe.
Python standard library only, so the same code runs on the Pi.
