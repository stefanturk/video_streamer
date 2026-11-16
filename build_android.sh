#!/bin/bash
# Build the APK (or run unit tests) in Docker. Usage: ./build_android.sh [test]
set -euo pipefail
cd "$(dirname "$0")"
IMG=videostreamer-android
docker image inspect $IMG >/dev/null 2>&1 || docker build --platform linux/amd64 -t $IMG docker/
mkdir -p dist
TASK=assembleDebug; [ "${1:-}" = "test" ] && TASK=testDebugUnitTest
docker run --rm --platform linux/amd64 -v "$PWD":/work -v videostreamer-gradle:/root/.gradle -v videostreamer-keys:/root/.android $IMG \
  bash -c "gradle --no-daemon --console=plain -Dorg.gradle.vfs.watch=false -Dorg.gradle.jvmargs=-Xmx3g $TASK -q 2>&1 | tail -60; rc=\${PIPESTATUS[0]}; \
  if [ '$TASK' = assembleDebug ] && [ \$rc -eq 0 ]; then cp app/build/outputs/apk/debug/app-debug.apk dist/videostreamer-debug.apk; fi; \
  chmod -R a+rwX app/build dist .gradle 2>/dev/null; exit \$rc"
[ "$TASK" = assembleDebug ] && ls -la dist/videostreamer-debug.apk || true
