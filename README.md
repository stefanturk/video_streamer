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

## Notes
- The Docker image is `linux/amd64` (Google ships no linux-arm64 aapt2). Gradle cache lives in the `videostreamer-gradle` Docker volume.
- Gradle comes from the image (pinned 8.10.2); no wrapper jar is committed.

## Switcher (`vsswitch/`)
Receives each phone's SRT stream with an `ffmpeg -c copy` listener (restarted when a phone drops, so late or reconnecting phones just join),
cuts to another *live* angle every `--hold` seconds **only at a keyframe**, and rewrites timestamps so the output is one continuous MPEG-TS. No re-encoding.
A source counts as live if it sent video in the last 2 s; a dead angle is never cut to, and if the current one dies the switcher moves on at the next keyframe.
Python standard library only, so the same code runs on the Pi.
