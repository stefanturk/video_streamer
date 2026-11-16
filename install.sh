#!/bin/bash
# Install the built APK on the phone over wireless adb and launch it.
set -euo pipefail
cd "$(dirname "$0")"
SER=$(tools/phone.sh connect)
adb -s "$SER" install -r --user 0 dist/videostreamer-debug.apk
for p in android.permission.CAMERA android.permission.POST_NOTIFICATIONS; do adb -s "$SER" shell pm grant org.videostreamer.app $p 2>/dev/null || true; done
adb -s "$SER" shell am start -n org.videostreamer.app/.MainActivity
