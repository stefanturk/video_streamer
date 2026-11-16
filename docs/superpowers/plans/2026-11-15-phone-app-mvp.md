# Phone App MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A native Kotlin Android app that records 4K to the phone's own storage at a proper bitrate while sending an independent 720p SRT stream to a computer (Mac now, Pi 4 later). This is the MVP of the phone half; it also settles whether the Pixel allows two independent encodes.

**Architecture:** CameraX binds two use cases to one camera: `VideoCapture` (4K, writes the file) and `Preview` whose surface is a 720p `MediaCodec` encoder input (the stream). Encoded stream frames go through a small MPEG-TS muxer to an SRT caller socket on a separate thread with a bounded queue that drops frames when the network is slow, so the stream can never block or corrupt the recording. A foreground `LifecycleService` (from Task 2 on) owns camera, encoder, socket and wake lock; the Activity is only a UI. **Camera rule (from review): `RigCamera` creates and binds both use cases once, at Start, and never rebinds while recording. "Stop stream" only stops the SRT sender; the 720p encoder keeps running. Rebinding mid-recording would kill the 4K file.**

**Tech Stack:** Kotlin, CameraX (`camera-video`, `camera-camera2`), MediaCodec, srtdroid (`io.github.thibaultbee.srtdroid:srtdroid-core`, prebuilt libsrt for Android; pin the version at Task 4), Gradle in Docker (`--platform linux/amd64`, same recipe family as `android_app_builder_stefan`), JUnit for pure logic, `ffprobe` on the Mac for hardware verification.

**Spec:** `docs/superpowers/specs/2026-11-15-video-streamer-design.md`

**Out of this plan (separate plans later):** the Pi 4 switcher and HDMI output; the second phone; smart cuts. Pi switcher can be developed in parallel using any SRT stream source.

## Global Constraints

- Recording: H.264, 3840x2160, 30 fps, 50 Mbps target, file saved on the phone (DCIM/VideoStreamer), never touched by the network code.
- Stream: H.264, 1280x720, 30 fps, 3 Mbps CBR, keyframe every 1 s, video only (no audio), MPEG-TS over SRT.
- SRT: phone is **caller**, latency 500 ms, no passphrase, destination typed as `host:port` (default port 9000).
- Devices: Pixel 8a (Tensor G3, Android 16, camera hardware level FULL, seen via wireless adb at 192.168.68.53) and Pixel 7. minSdk 31, targetSdk 35.
- Build: Docker only, no JDK or Android SDK installed on the Mac. Install and logs through wireless adb (`adb pair` / `adb connect`; discover with `adb mdns services`).
- Controls: one screen, big Record/Stream button, status line, red "LIVE" bar while streaming; wake lock keeps the screen on; foreground service keeps the app alive.
- Package: `org.videostreamer.app`. App folder: `/Users/the owner/Desktop/Python/video_streamer`.
- Commits follow the root `CLAUDE.md` two-part format (User-facing first, Technical below). Project is not a git repo yet; Task 1 runs `git init`.
- Secrets or phone IPs never committed.

## Review Focus

1. Stream destination unreachable at start: recording still starts; status says "No stream: can't reach <host>"; retries every 5 s.
2. Wi-Fi drops mid-show: recording continues untouched; stream reconnects automatically; LIVE bar turns grey while disconnected.
3. Phone storage nearly full: refuse to start recording with a clear status; stop recording cleanly with the file finalized when under 500 MB free.
4. Phone too hot or battery under 10%: stream stops first (recording keeps going), status warns; recording is the last thing to be dropped.
5. Screen off, app backgrounded, camera taken by another app, or permission denied: service keeps running with the camera, or reports exactly what is missing; no crash loop.

---

### Task 1: Docker Android build + hello-world APK on the phone

**Files:**
- Create: `docker/Dockerfile` (Ubuntu + JDK 17 + Android cmdline-tools + platform 35 + build-tools + Gradle wrapper cache)
- Create: `build_android.sh` (builds image once, runs `./gradlew assembleDebug` in a container with `--platform linux/amd64`, mounts the project, caches `~/.gradle` in a Docker volume, copies the APK to `dist/videostreamer-debug.apk`)
- Create: `install.sh` (finds the phone with `adb mdns services`, runs `adb connect` if needed, `adb install -r dist/videostreamer-debug.apk`, launches the app)
- Create: Gradle project skeleton: `settings.gradle.kts`, `build.gradle.kts`, `app/build.gradle.kts`, `gradle/libs.versions.toml`, `app/src/main/AndroidManifest.xml`, `app/src/main/java/org/videostreamer/app/MainActivity.kt` (shows text "video_streamer")
- Create: `.gitignore` (`dist/`, `.gradle/`, `build/`, `local.properties`, `*.apk`), `README.md` (command-first table: build, install, listen, soak)

**Interfaces:**
- Produces: `./build_android.sh` -> `dist/videostreamer-debug.apk`; `./install.sh` installs and launches it. Every later task's "build and install" step means these two commands.

- [ ] **Step 1: Write `docker/Dockerfile` and `build_android.sh`.** Pin cmdline-tools, platform 35, build-tools 35.0.0, NDK-free. Install a pinned Gradle in the image and run `gradle wrapper` there (no `gradle-wrapper.jar` exists yet). Run Gradle with `--no-daemon -Dorg.gradle.jvmargs=-Xmx4g`, `~/.gradle` in a named Docker volume. Subcommands: `./build_android.sh` (assembleDebug) and `./build_android.sh test` (testDebugUnitTest). Before building, require Docker Desktop's "Use Rosetta for x86/amd64 emulation" and 8 GB memory (QEMU makes Gradle/aapt2 very slow or crash). No arm64 aapt2 fallback exists (Google publishes none); if amd64 fails, stop and report. Container user must own `dist/` files on the Mac. `install.sh` uses `adb install -r --user 0` (work profile note in the skill).
- [ ] **Step 2: Create the Gradle skeleton and `MainActivity` showing "video_streamer".**
- [ ] **Step 3: Build.** Run `./build_android.sh`. Expected: `dist/videostreamer-debug.apk` exists, exit 0. If the image build fails under emulation, record the error in README and fall back to adding `--platform linux/arm64` with arm64 aapt2 override.
- [ ] **Step 4: Install.** Run `./install.sh`. Expected: app opens on the Pixel 8a showing "video_streamer".
- [ ] **Step 5: `git init`, commit** (message in CLAUDE.md format, "video_streamer: Release 0 — Docker build and hello-world").

### Task 2: 4K recording at 50 Mbps

**Files:**
- Create: `app/src/main/java/org/videostreamer/app/camera/RigCamera.kt`
- Create: `app/src/main/java/org/videostreamer/app/camera/Recorder4k.kt`
- Modify: `AndroidManifest.xml` (CAMERA, RECORD_AUDIO not requested, WAKE_LOCK, FOREGROUND_SERVICE, FOREGROUND_SERVICE_CAMERA, POST_NOTIFICATIONS)
- Modify: `MainActivity.kt` (runtime permission request; Record button that starts/stops; shows file path)
- Create: `tools/check_recording.sh <file>`

**Interfaces:**
- Produces:
  - `class RigCamera(context: Context, lifecycleOwner: LifecycleOwner)` creates the `VideoCapture<Recorder>` once and exposes it as `val videoCapture`; `fun bind(previewSurfaceProvider: Preview.SurfaceProvider?, onError: (String) -> Unit)` is called once at Start; `fun unbind()` only at full Stop. Both use cases set to 30 fps (`setTargetFrameRate(Range(30,30))`, or Camera2Interop `CONTROL_AE_TARGET_FPS_RANGE` 30-30) so a dark stage does not drop below 30. Activity locked to landscape; the Preview/stream rotation is verified in both landscape mountings (reverse landscape must not stream upside down).
  - `class Recorder4k(videoCapture: VideoCapture<Recorder>)` with `fun start(): Result<Uri>` (file under DCIM/VideoStreamer named `VS_yyyyMMdd_HHmmss.mp4`), `fun stop()`, `val state: StateFlow<RecState>`; `sealed class RecState { Idle; Recording(since: Long); Failed(message: String) }`. A periodic free-space check stops cleanly (file finalized) under 500 MB free.
  - Recorder built with `Recorder.Builder().setQualitySelector(QualitySelector.from(Quality.UHD)).setTargetVideoEncodingBitRate(50_000_000)`; no audio. Needs CameraX 1.3+; pin 1.4.x.
  - Hosted in `RigService : LifecycleService` from this task (foreground, type camera) so the Task 5 rewrite does not move camera ownership.
- `tools/check_recording.sh` pulls the newest `VS_*.mp4` over adb and prints codec, width, height, bit_rate via `ffprobe`; exits non-zero unless width=3840, height=2160 and bitrate >= 35 Mbps.

- [ ] **Step 1: Write `RigCamera`/`Recorder4k`; Record button toggles recording.**
- [ ] **Step 2: Build, install, record 30 s on the Pixel 8a.**
- [ ] **Step 3: Run `tools/check_recording.sh`.** Expected: `3840x2160`, H.264, bitrate >= 35 Mbps, plays (`ffprobe -v error` prints nothing). Larix recorded only 2.4 Mbps, so this is the first thing to beat.
- [ ] **Step 4: Commit.**

### Task 3: Independent 720p stream encoder from the Preview surface

**Files:**
- Create: `app/src/main/java/org/videostreamer/app/stream/StreamEncoder.kt`
- Modify: `RigCamera.kt` (`bind` attaches `Preview` with a `ResolutionSelector` targeting 1280x720 and the encoder's surface)
- Test: `app/src/test/java/org/videostreamer/app/stream/EncodedFrameQueueTest.kt`
- Create: `app/src/main/java/org/videostreamer/app/stream/EncodedFrameQueue.kt`

**Interfaces:**
- Produces:
  - `data class EncodedFrame(val data: ByteArray, val ptsUs: Long, val isKeyframe: Boolean)`.
  - `class EncodedFrameQueue(maxFrames: Int = 30)` with `fun offer(frame: EncodedFrame)` (never blocks; on overflow drops frames up to the next keyframe, because dropping one P-frame corrupts the picture until then), `fun take(): EncodedFrame` (blocking), `fun clear()`, `val droppedCount: Int`.
  - `class StreamEncoder(onFrame: (EncodedFrame) -> Unit)` with `fun start()`, `fun stop()`, `fun requestKeyframe()` (`PARAMETER_KEY_REQUEST_SYNC_FRAME`), `val surfaceProvider: Preview.SurfaceProvider`. MIME `video/avc`, 1280x720, 30 fps, 3 Mbps, `KEY_I_FRAME_INTERVAL` 1, `KEY_MAX_B_FRAMES` 0. Check `isBitrateModeSupported(CBR)` on the device encoder; fall back to VBR and log which mode was used. The codec is configured inside `onSurfaceRequested` using `request.resolution` (CameraX may return a different size than asked); release the codec only after the `provideSurface` result callback fires.
  - SPS/PPS: save the `BUFFER_FLAG_CODEC_CONFIG` buffer (never queue it as a frame) and prepend it to every keyframe yourself; do not rely on `KEY_PREPEND_HEADER_TO_SYNC_FRAMES`.
  - On every reconnect the sender clears the queue and calls `requestKeyframe()`.

- [ ] **Step 1: Write the failing tests** `fullQueueDropsToNextKeyframe` (fill 30 frames with keyframes every 10, offer one more, assert the queue now starts at a keyframe and `droppedCount > 0`), `offerNeverBlocks` (offer 1000 frames with no consumer completes under 1 s), and `clearEmptiesQueue`.
- [ ] **Step 2: Run `./gradlew testDebugUnitTest` via `./build_android.sh test`.** Expected: FAIL (class missing).
- [ ] **Step 3: Implement `EncodedFrameQueue`, then `StreamEncoder` and wire into `RigCamera.bind`.**
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: On the phone, record 4K and run the stream encoder at the same time for 30 s with frames dumped to a debug file `stream_debug.h264`.** Pull it; `ffprobe -show_entries stream=width,height` must show 1280x720; bitrate = file size / 30 s must be ~3 Mbps (raw .h264 gives no reliable ffprobe bitrate); keyframes ~1 s apart (`-show_frames`). This is the real proof of two independent encodes: the 4K file from Task 2's check must still show 3840x2160 and >= 35 Mbps in the same run.
- [ ] **Step 6: Commit.**

### Task 3b: Live monitor and zoom (added at the owner's request)

the owner must be able to see the shot (low quality is fine) and switch zoom between **0.5x, 1x and 2x**.

**Design (ruling):** the on-screen monitor is the **decoded 720p stream**, not a third camera surface. A third PRIV surface next to the 4K recorder and the 720p encoder is not a guaranteed combination, but a hardware decoder drawing the encoder's own output to a `SurfaceView` costs no camera surface. It shows exactly what is streamed. The decoder runs only while the Activity is visible.

**Files:**
- Create: `app/src/main/java/org/videostreamer/app/stream/MonitorDecoder.kt`
- Modify: `RigCamera.kt` (keep the `Camera` returned by `bindToLifecycle`; add `fun setZoom(ratio: Float)`, `val zoomRange: ClosedFloatingPointRange<Float>`), `RigService.kt` (exposes frames to the Activity), `MainActivity.kt` (SurfaceView + buttons 0.5x / 1x / 2x, current zoom highlighted)
- Test: `app/src/test/java/org/videostreamer/app/ZoomPolicyTest.kt`; `ZoomPolicy.kt`

**Interfaces:**
- `object ZoomPolicy { val PRESETS = listOf(0.5f, 1f, 2f); fun clamp(ratio: Float, min: Float, max: Float): Float; fun availablePresets(min: Float, max: Float): List<Float> }`
- `class MonitorDecoder(surface: Surface)` with `fun feed(frame: EncodedFrame)`, `fun release()`.
- Zoom changes use `CameraControl.setZoomRatio` (a capture parameter, no rebind) and apply to both the 4K file and the stream.

- [ ] **Step 1: Write the failing tests** `presetsAreHalfOneTwo`, `clampKeepsRatioInsideCameraRange`, `availablePresetsDropsHalfWhenCameraHasNoUltrawide` (min 1.0 gives 1x, 2x only).
- [ ] **Step 2: Run tests.** Expected: FAIL (ZoomPolicy missing).
- [ ] **Step 3: Implement `ZoomPolicy`, `RigCamera.setZoom`, `MonitorDecoder`, UI.**
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: On the phone:** screenshot at 0.5x, 1x, 2x shows a visibly different field of view; the monitor shows a live picture; the 4K recording during a zoom change still passes `check_recording.sh` including the not-black check (this closes the Task 2 black-frame item).
- [ ] **Step 6: Commit.**

### Task 4: MPEG-TS muxer and SRT sender

**Files:**
- Create: `app/src/main/java/org/videostreamer/app/stream/TsMuxer.kt`
- Create: `app/src/main/java/org/videostreamer/app/stream/SrtSender.kt`
- Test: `app/src/test/java/org/videostreamer/app/stream/TsMuxerTest.kt`
- Modify: `app/build.gradle.kts` (srtdroid dependency, version pinned and noted in README)
- Create: `tools/listen.sh` (prints the Mac's current IP and instructions for the listener; **OBS Media Source `srt://0.0.0.0:9000?mode=listener`, format `mpegts`, is the default listener and needs no install** (worked in the Larix test). Optional: `brew install srt` for `srt-live-transmit` into `ffplay`, only if the owner approves.)

**Interfaces:**
- Consumes: `EncodedFrame`, `EncodedFrameQueue` (Task 3).
- Produces:
  - `class TsMuxer` with `fun pat(): ByteArray`, `fun pmt(): ByteArray`, `fun packetize(frame: EncodedFrame): ByteArray` (188-byte TS packets, video PID 0x100, PES with PTS, PAT/PMT repeated before each keyframe).
  - `class SrtSender(host: String, port: Int, queue: EncodedFrameQueue, onState: (SendState) -> Unit)` with `fun start()`, `fun stop()`; `sealed class SendState { Connecting; Connected; Disconnected(reason: String) }`. Caller mode, latency 500 ms, reconnect every 5 s after a failure, runs on its own thread, never throws into the camera thread.

- [ ] **Step 0: 30-minute look at StreamPack** (same author as srtdroid, has a Kotlin TS muxer; v3 may already do separate record and stream encoders). Reuse its muxer if it fits; otherwise continue below. Note the decision in README.
- [ ] **Step 1: Write the failing tests** `everyPacketIs188BytesWithSyncByte` (all packets start 0x47, length multiple of 188), `keyframePrecededByPatAndPmt`, `ptsIsMonotonicAndStartsAtZero` (PES PTS parsed back out, 90 kHz, masked to 33 bits), `pcrPresentWithin100ms` (PMT `PCR_PID=0x100`), `keyframeHasRandomAccessIndicator`, `eachFrameStartsWithAud`, `continuityCountersAreSeparatePerPid`, `senderChunksAre1316Bytes` (SRT live payload is 7x188), and a test that writes a `.ts` file which the Mac checks with `ffmpeg -v error -i x.ts -f null -` (Mac ffmpeg reads files without libsrt) with no errors.
- [ ] **Step 2: Run tests.** Expected: FAIL.
- [ ] **Step 3: Implement `TsMuxer`.** Hand-written, video only. Needs: PCR in the adaptation field (at least every 100 ms), an AUD before each frame, random_access_indicator on keyframes, MPEG-2 CRC32 on PAT/PMT, stuffing through the adaptation field (not 0xFF in the payload).
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: Implement `SrtSender` with srtdroid.**
- [ ] **Step 6: On the phone, stream to the Mac listener (`tools/listen.sh`, Mac IP from `ipconfig getifaddr en0`) while recording 4K for 2 minutes.** Expected: picture in ffplay or OBS, delay under 2 s, 4K file still passes `tools/check_recording.sh`.
- [ ] **Step 7: Commit.**

### Task 5: Foreground service, wake lock, one-screen UI

**Files:**
- Create: `app/src/main/java/org/videostreamer/app/RigService.kt` (owns `RigCamera`, `Recorder4k`, `StreamEncoder`, `SrtSender`, wake lock)
- Create: `app/src/main/java/org/videostreamer/app/RigState.kt`
- Test: `app/src/test/java/org/videostreamer/app/RigStateTest.kt`
- Modify: `MainActivity.kt`, `AndroidManifest.xml` (service with `foregroundServiceType="camera"`), `res/layout` or Compose UI (one screen)

**Interfaces:**
- Produces:
  - `data class RigState(val rec: RecState, val send: SendState, val destination: String, val freeBytes: Long, val batteryPct: Int, val tempC: Float)`.
  - `fun RigState.statusLine(): String` (pure, tested): e.g. `"REC 00:42 · LIVE · 3.0 Mbps"`, `"REC 00:42 · stream reconnecting"`, `"Not recording: storage full"`.
  - `fun RigState.isLive(): Boolean` true only when `send is Connected`. The red LIVE bar uses it; grey when streaming wanted but not connected.
  - Service API (bound or via `StateFlow`): `start(destination: String)`, `stop()`, `rigState: StateFlow<RigState>`.
- UI: destination text field (remembered), one big button (Start -> Stop), status line, red LIVE bar, screen kept on, brightness dimmed to minimum after 30 s.

- [ ] **Step 1: Write the failing tests** for each Review Focus line: `unreachableDestinationStillRecords` (status mentions no-stream, `rec` unaffected), `disconnectKeepsRecordingStateAndGreysLive`, `lowStorageRefusesToStart`, `storageUnder500MbStopsRecordingCleanly`, `hotOrLowBatteryStopsStreamFirst` (PowerManager thermal status: SEVERE stops the stream, CRITICAL stops the recording; battery under 10% stops the stream), `liveBarOnlyWhenConnected`, `permissionDeniedReportsWhatIsMissing`, `cameraInUseReportsErrorWithoutCrashLoop`, plus a `SrtSender` test against a fake socket: `retriesEvery5sAfterFailure` and `reconnectClearsQueueAndRequestsKeyframe`.
- Stop-stream and reconnect paths never call `bind`/`unbind` (see architecture camera rule).
- [ ] **Step 2: Run tests.** Expected: FAIL.
- [ ] **Step 3: Implement `RigState`/`statusLine`/policy functions, then `RigService` and the UI.**
- [ ] **Step 4: Run tests.** Expected: PASS.
- [ ] **Step 5: On the phone: start, turn the screen off, wait 2 minutes, turn it on.** Expected: still recording and live. Then kill the Mac listener mid-run and restart it: stream resumes, recording file unaffected.
- [ ] **Step 6: Commit.**

### Task 6: Soak test on the Pixel 8a (then the Pixel 7)

**Files:**
- Create: `tools/soak.sh <minutes>` (logs `dumpsys battery` temperature and level, `dumpsys thermalservice` status and the app's dropped-frame count every 10 s to `soak_<date>.csv`; at the end runs `check_recording.sh` plus `ffmpeg -v error -i file -f null -` to decode the whole file)
- Modify: `README.md` (record results table: model, minutes, max temp, battery drop, dropped frames, stream delay, 4K file OK)

**Interfaces:**
- Consumes: Task 2 `check_recording.sh`, Task 3 `droppedCount` (exposed in status line), Task 5 service.

- [ ] **Step 1: Write `tools/soak.sh`.**
- [ ] **Step 1b: The app logs a `VSStats` logcat line every 10 s** (dropped frames, free space, battery, thermal status, send state) for `soak.sh` to collect. Do the Wi-Fi-drop test over USB adb, because wireless adb dies when wifi drops.
- [ ] **Step 2: Run a 15-minute soak (50 Mbps reaches ~4 GB at about 11 minutes, so 10 minutes would never cross the 4 GB mark) on the Pixel 8a, plugged in, screen dimmed, stream to the Mac.** Expected: file decodes with no errors, dimensions and bitrate still pass, stream held, temperature and battery trend written to the CSV.
- [ ] **Step 3: Repeat on the Pixel 7.** Record results for both in the README table.
- [ ] **Step 4: Commit with a release tag `Release 1`.**

---

## Self-review

- **Spec coverage:** G1 (4K + SRT 720p) -> Tasks 2-4; reliability (wake lock, service, big button, LIVE bar) -> Task 5; Test 1 (10 min) and heat/battery -> Task 6; Docker Gradle -> Task 1; Pixel 7 -> Task 6. G2/G3 (Pi switcher) and later stages are intentionally a separate plan.
- **Type consistency:** `EncodedFrame`, `EncodedFrameQueue`, `RecState`, `SendState`, `RigState` are defined once and reused with the same names.
- **Open items for the builder (decide and note in README):** exact CameraX and srtdroid versions; whether `Preview` at 720p plus `VideoCapture` UHD binds on the 8a as a pair (if CameraX refuses, fall back to the Camera2 session with two surfaces, same classes).
