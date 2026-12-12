#!/bin/bash
# Build "Video Streamer.app" - the double-clickable Mac app for the control room (see mac/launcher.py).
#
#   ./make_app.sh              -> builds into /Applications (or ~/Applications if that isn't writable)
#   ./make_app.sh /some/dir    -> builds somewhere else
#
# Mac only. The Pi keeps running the same code and never uses this. Steezy Studio runs this with
# PYTHON set to its own engine Python (pywebview, Python 3.12: vsapp needs audioop, gone in 3.13);
# the same engine's ffmpeg (with SRT) does the video, so no Docker.
#
# Like the other Studio apps, the bundle carries a COPY of the code and runs from inside itself:
# macOS blocks apps from reading ~/Desktop, ~/Documents and ~/Downloads, which is where this repo
# lives. Re-run this after changing any code. Settings, band assets, logs and the guests' certificate
# go to ~/Library/Application Support/Video Streamer, never into the bundle. Band assets, settings
# and secrets are NEVER copied in.

set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NAME="Video Streamer"
# Shared build helpers (where apps go, icon making, sweeping old copies) live in Steezy Studio.
STEEZY="${STEEZY_BUILD:-$REPO/../steezy_studio/build}"
. "$STEEZY/lib.sh" 2>/dev/null || true
if declare -F steezy_dest >/dev/null; then DEST="$(steezy_dest "${1:-}")"
elif [ -n "${1:-}" ]; then DEST="$1"
elif [ -w /Applications ]; then DEST="/Applications"
else DEST="$HOME/Applications"; fi
FINAL_APP="$DEST/$NAME.app"
APP="$DEST/.$NAME.app.building"      # built beside, swapped in at the end
ENGINE_PY="$HOME/Library/Application Support/Steezy Studio/engine/python/bin/python3"
if [ -z "${PYTHON:-}" ] && [ -x "$ENGINE_PY" ]; then PYTHON="$ENGINE_PY"; fi
PYTHON="${PYTHON:-$(command -v python3)}"
ARCH="$("$PYTHON" -c 'import platform; print(platform.machine())')"

case "$DEST" in
    "$HOME"/Desktop/*|"$HOME"/Documents/*|"$HOME"/Downloads/*)
        echo "Refusing to build into $DEST - macOS blocks apps from reading" >&2
        echo "Desktop, Documents and Downloads, so the app couldn't start." >&2
        exit 1
        ;;
esac
if ! "$PYTHON" -c 'import webview, audioop' >/dev/null 2>&1; then
    echo "$PYTHON can't run the app: it needs pywebview and Python 3.12 or older (audioop)." >&2
    echo "Build it from Steezy Studio, or: PYTHON=/path/to/python3.12 ./make_app.sh" >&2
    exit 1
fi
[ -f "$STEEZY/pi_or_mac.py" ] || { echo "Missing $STEEZY/pi_or_mac.py (Steezy Studio's start page); the app can't open without it." >&2; exit 1; }

mkdir -p "$DEST"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
RES="$APP/Contents/Resources"

cp -R "$REPO/vsapp" "$REPO/vsswitch" "$RES/"
rm -rf "$RES/vsapp/tests" "$RES/vsswitch/tests"
cp "$REPO/mac/launcher.py" "$RES/launcher.py"
cp "$REPO/mac/mac_camera.py" "$RES/mac_camera.py"
cp "$REPO/mac/reconnect.py" "$RES/reconnect.py"        # finds the Pi again after the Mac loses its network (2026-12-12)
cp "$REPO/tools/mac_helper.py" "$RES/mac_helper.py"        # receives the phones' files (no Pi needed)
cp "$REPO/tools/mac_filer.py" "$RES/mac_filer.py"          # puts each checked file of a set at its final name (2026-11-25)
cp "$STEEZY/pi_or_mac.py" "$RES/pi_or_mac.py"
find "$RES" -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
rm -f "$RES"/settings.json "$RES"/secrets.local.json

# MediaMTX: the near-live preview and the guests' cameras. Fetched (checksum-checked) when missing;
# without it the app still runs (HLS preview, no guest filming). Its release is Apple-silicon only here.
if [ "$ARCH" = "arm64" ]; then
    [ -x "$REPO/tools/mediamtx/bin-mac/mediamtx" ] || MAC=1 "$REPO/tools/fetch_mediamtx.sh" >&2 || true
    if [ -x "$REPO/tools/mediamtx/bin-mac/mediamtx" ]; then
        mkdir -p "$RES/mediamtx"
        cp "$REPO/tools/mediamtx/bin-mac/mediamtx" "$REPO/tools/mediamtx/mediamtx-mac.yml" "$RES/mediamtx/"
    else
        echo "Warning: no MediaMTX; the app will use the slower HLS preview and guests can't film." >&2
    fi
fi

# The Dock icon from assets/app_icon.svg (the phones' app icon too).
if declare -F steezy_icns >/dev/null; then
    steezy_icns "$REPO/assets/app_icon.svg" "$RES/$NAME.icns" "$PYTHON" || true
else
    echo "Warning: Steezy Studio's build helpers weren't found next to this folder; no icon." >&2
fi

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>$NAME</string>
    <key>CFBundleDisplayName</key>
    <string>$NAME</string>
    <key>CFBundleIdentifier</key>
    <string>com.stefan.videostreamer</string>
    <key>CFBundleVersion</key>
    <string>1.0</string>
    <key>CFBundleShortVersionString</key>
    <string>1.0</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleExecutable</key>
    <string>$NAME</string>
    <key>CFBundleIconFile</key>
    <string>$NAME</string>
    <key>LSUIElement</key>
    <false/>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSLocalNetworkUsageDescription</key>
    <string>Video Streamer receives the phones' cameras and serves the control room on your local network.</string>
    <key>NSCameraUsageDescription</key>
    <string>Video Streamer films with this computer's camera when you press Film.</string>
    <key>NSMicrophoneUsageDescription</key>
    <string>Video Streamer sends this computer's sound when you press Film.</string>
    <key>NSAudioCaptureUsageDescription</key>
    <string>Video Streamer can use what this computer plays (Computer output) as the show's sound, without a cable or microphone.</string>
</dict>
</plist>
PLIST

cat > "$APP/Contents/MacOS/$NAME" <<LAUNCHER
#!/bin/bash
# Generated by make_app.sh - edit that, not this.
# Everything is logged, and any failure to start raises a dialog: silence is never an outcome.

LOG="\$HOME/Library/Logs/video_streamer.log"
mkdir -p "\$(dirname "\$LOG")"
echo "--- \$(date) ---" >> "\$LOG"

HERE="\$(cd "\$(dirname "\$0")" && pwd)"
cd "\$HERE/../Resources" || exit 1
/usr/bin/arch -$ARCH "$PYTHON" -u launcher.py "\$@" >> "\$LOG" 2>&1
status=\$?

if [ \$status -ne 0 ]; then
    detail="\$(tail -n 3 "\$LOG" | tr '"' "'")"
    osascript -e "display dialog \"$NAME could not start.

\$detail

Full log: \$LOG\" with title \"$NAME\" buttons {\"OK\"} default button 1 with icon caution" >/dev/null 2>&1
fi

exit \$status
LAUNCHER

chmod +x "$APP/Contents/MacOS/$NAME"

# The login receiver is its OWN small app (2026-12-05). Started from this bundle it counted as "Video Streamer already running",
# so the Dock icon only woke the windowless copy and no window ever opened. As a separate bundle id the Dock icon opens a window,
# and macOS still asks an app (this helper) for the 2TB.
BG_NAME="$NAME Background"
BG="$APP/Contents/Library/LoginItems/$BG_NAME.app"
mkdir -p "$BG/Contents/MacOS"
cat > "$BG/Contents/Info.plist" <<BGPLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key><string>$BG_NAME</string>
    <key>CFBundleDisplayName</key><string>$BG_NAME</string>
    <key>CFBundleIdentifier</key><string>com.stefan.videostreamer.background-helper</string>
    <key>CFBundleExecutable</key><string>$BG_NAME</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleVersion</key><string>1</string>
    <key>LSUIElement</key><true/>
    <key>NSLocalNetworkUsageDescription</key>
    <string>Video Streamer receives the phones' recordings in the background.</string>
</dict>
</plist>
BGPLIST
cat > "$BG/Contents/MacOS/$BG_NAME" <<BGEXE
#!/bin/bash
# Generated by make_app.sh: runs the main app's own launcher as the background receiver.
HERE="\$(cd "\$(dirname "\$0")" && pwd)"
exec "\$HERE/../../../../../MacOS/$NAME" --background
BGEXE
chmod +x "$BG/Contents/MacOS/$BG_NAME"
# The Steezy Studio certificate when there is one, so macOS asks for the mic/camera once, not after every rebuild.
# the Computer output helper (what this Mac plays): built into the app so macOS asks for System Audio Recording for THIS app; skips quietly without swiftc
if declare -F steezy_build_tap >/dev/null; then steezy_build_tap "$APP" || true; fi
if declare -F steezy_sign >/dev/null; then steezy_sign "$APP"; else codesign --force --deep --sign - "$APP" 2>/dev/null || true; fi

# Swap the finished app in with no gap (a Dock pin that looks while it's half-built shows a ?),
# then move any old copy's Dock pin across and remove it.
if declare -F steezy_install_app >/dev/null; then steezy_install_app "$APP" "$FINAL_APP"
else rm -rf "$FINAL_APP"; mv "$APP" "$FINAL_APP"; fi
APP="$FINAL_APP"
declare -F steezy_sweep_old_copy >/dev/null && steezy_sweep_old_copy "$DEST" "$NAME"
echo "Built $APP"
echo "Double-click it, or drag it to your Dock."
