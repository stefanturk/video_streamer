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

Needs: Docker Desktop (8 GB+ memory), adb with the phone paired (Settings -> Developer options -> Wireless debugging -> Pair device with pairing code, then `adb pair ip:port code`).

## Notes
- The Docker image is `linux/amd64` (Google ships no linux-arm64 aapt2). Gradle cache lives in the `videostreamer-gradle` Docker volume.
- Gradle comes from the image (pinned 8.10.2); no wrapper jar is committed.
