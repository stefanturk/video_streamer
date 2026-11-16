# video_streamer: live multi-camera backdrop (design + plan)

## Context
the owner plays live music shows and wants a video of the band projected behind them in real time, like a venue's
video wall. Several Pixels film from different angles. The picture on the projector cuts between angles
automatically. Each phone also records full 4K to its own storage as a bonus. The 4K recording must never be
hurt by Wi-Fi or anything else. Long term it should not need the Mac. Later, the stage-lighting Pi may become a
"director" that picks cuts intelligently (music_detector/whoplays logic).

Replaced early idea (rejected by the owner): "render the final video afterward from 4K files". The live projected
picture is the product, so cuts must happen live.

## Goals
- G1: Pixel 8 (and Pixel 7) records 4K to local storage, while streaming ~720p / 2-4 Mbps over SRT.
- G2: Switcher picks a random camera every 6 s (no brain, no detector, no clock sync) and outputs it fullscreen
  to a projector over HDMI.
- G3: Runs on the existing stage-lighting Pi 4 (stagepi, 192.168.8.161), no Mac required. Mac/OBS only as prototype aid.
- G4: Find limits and hardware needs early.

## Non-goals (MVP)
Intelligent switching, fades/overlays, phone clock sync, post-show editing, audio sync with the music,
more than ~3 phones.

## Anti-goals
Any design where the stream encode can corrupt or drop the 4K file. Anything that makes the lights stutter.

## Facts found
- stagepi: Raspberry Pi 4 Model B Rev 1.5, ~2 GB RAM, Debian 12 aarch64, load ~0.4/4 cores, 43 C, not throttled,
  25 GB free, 2x micro-HDMI both disconnected, no ffmpeg/gstreamer/mpv installed. Wired to the GL.iNet travel router router.
  Access: stage_lighting/scripts/pi_offline_deploy.sh pattern (password from the secrets lookup in those scripts).
- No Kotlin/Gradle project exists in ~/Desktop/Python; every Android app is Python via Buildozer
  (banana_phone/build_android.sh, skill android_app_builder_stefan). Native Kotlin app is a new build recipe.
- No OBS/SRT code exists. banana_phone has UDP beacon + foreground service + heartbeat-file patterns worth reusing for discovery.
- Pi 4 has hardware H.264 decode; 720p is easy. Pi 5 would not.

## Approaches considered
1. OBS on Mac, random scene switch by a ~20-line script. Fastest to see, but needs the Mac. Use only as optional prototype.
2. **Chosen: Pi 4 as switcher + HDMI output.** Phones push SRT to the Pi; a small Python program on the Pi
   (GStreamer or ffmpeg) receives N streams, forwards one at a time, switching at keyframes every 6 s, to HDMI.
   Cuts only. Pi stays the future director.
3. Separate mini PC (Intel N100) for video, Pi directs only. Fallback if video load hurts the lighting timing.
Recommendation and fallback order: 2, then 3.

## Plan (order)
1. **Larix test (20 min, the owner's Pixel 8):** Larix Broadcaster -> SRT to a listener on the Mac (OBS Media Source
   `srt://0.0.0.0:9000?mode=listener` or `ffplay`). 720p/30fps/3000 kbps/keyframe 1 s. Turn on local recording and check
   the recorded file's resolution. Answers: can 4K record + stream coexist in an existing app?
2. **Camera-limits check via adb** on Pixel 8 and 7 (`adb shell dumpsys media.camera`): supported stream combinations,
   hardware level.
3. **Pi switcher prototype** (can run in parallel with step 1, any stream source such as Larix or a laptop):
   install ffmpeg/GStreamer (offline debs from the Mac if the Pi has no internet), HDMI out via kmssink on a lite OS,
   random 6 s keyframe-aligned cut. Ask the owner before touching the live Pi; never during a show.
4. **Measure on the Pi:** lighting loop timing with video running (run video at low priority/nice), CPU, temperature, cut glitches, end-to-end delay.
5. **If Larix cannot do 4K + stream:** build a thin native Kotlin/CameraX app (Gradle; Docker `--platform linux/amd64` or
   native command-line SDK on the Mac): hardware-encoded 4K file, second ~720p encode via SRT, wake lock, foreground service,
   big Record/Stream button, status line, red LIVE bar, setup via QR or typed address. Fallback if the camera refuses two outputs:
   stream a crop or lower-fps copy.
6. **Second phone (Pixel 7), heat/battery tests** (stand, cooling, plugged in, dimmed screen), then 10-minute tests:
   file plays cleanly, stream holds, 4K intact.
7. Later: Pi director with smart cuts (music_detector/core/whoplays.py), fades via an N100 box.

## Risks
- Second encode on the Pixel camera (main unknown, ~75% it works), heat and battery.
- Pi 4 load/thermals while running lights; the router's Wi-Fi capacity and channel noise at venues.
- SRT delay 0.5-2 s (acceptable for a backdrop); HDMI cable run to the projector.

## Verification
- Larix test: recorded file resolution is 3840x2160 while the stream plays on the Mac.
- Pi: `ffprobe`/player shows the stream; HDMI status reads connected; load stays low; lights keep steady timing.
- Full MVP: 2 phones, 10 min, random cuts every ~6 s on the projector, both 4K files play cleanly afterward.

## Conventions to follow
Root CLAUDE.md commit format (User-facing / Technical). New app folder video_streamer/ with its own README (command-first, tables),
pytest `tests/`, secrets gitignored, deploy script modelled on stage_lighting/scripts/pi_offline_deploy.sh.
