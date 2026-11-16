# First real-phone test: fixes (2026-11-16, Release 0.16)

Goal: Start Show makes every phone record and stream on demand, with no phone-side fiddling. The iPad always shows a
picture. Taps always work. Alerts are short. The band's logo or videos play in quiet moments.

## What the test found (root causes)
1. **Phones never streamed to the Pi.**
   - (a) Each phone had an old saved "stream address" (the Mac, 192.168.68.52:9000). The phone's own Start button streamed
     there and retried forever. (Fixed by hand on both phones.)
   - (b) A Stop pressed on the phone sets `streamSuppressed`, and only the phone's own Start clears it. A recording
     restarted by host.local (Start Show) leaves the phone deaf to "stream", so the Pi asks, gets nothing, and marks it failed.
   - (c) A failed phone is skipped for 30 s, and taps on it are ignored ("I'm the controller" is broken).
2. **The iPad program view was black.** logind deleted `/dev/shm/video_lan_hls` whenever the last ssh session closed.
   (Fixed and deployed: `/run/video_lan/hls`.) The logo clip itself is the real LogoNeon.
3. **The 7a refused to record** below 20% battery when not charging. the owner: record anyway, let it run down.
4. **Alerts were duplicated:** "battery 6%" + "battery low" + "not recording" + "about N min left".
5. With HDMI on and no TV, mpv restarted every second. (Fixed and deployed: it only starts when a TV is connected.)

## Decisions (the owner, 2026-11-16)
- Restart the 8a now (done; its test recording was stopped cleanly first).
- **TVs always on:** the logo plays whenever no show is running (black if the band has no logo). The output selector goes away.
- **Non-camera sources** (logo images, brand videos) are tiles. Tapping one plays it. the owner picks which one is the
  "quiet" source (what auto shows when the band is quiet).
- **Assets:** per band, from a folder on the Mac (today: the Drive `Band AeBungus/Brand` folder). Sync from the Mac now
  and then (the venue may have no internet). The folder may move; the owner will say. Now: LogoNeon plus the Stage Backdrop
  video, as a short, small 1080p copy. Never make a text placeholder; with no logo, show black.
- **Prototype recordings are junk:** keep recording at full quality, but delete each file once it has been confirmed saved.

## Tasks
### A. Phone app (APK 0.16; install with `--user 0` only)
1. `RigPolicy`:
   - no battery refusal to start recording;
   - stop recording only at <=2% to save the file;
   - no low-battery stream stop;
   - heat rules stay.
   - Tests in `RigPolicyTest`.
2. Streaming is decided by host.local only:
   - remove `streamSuppressed` and the manual stream-address field and pref (and drop the old pref on start);
   - the phone's Start/Stop buttons only start/stop the recording.
   - Tests in `UplinkProtocolTest`.
3. New command `purge`: delete finished recordings older than the current one (never the file being written). Report
   `files` (count) and `files_gb` in the status.
### B. Server (vsapp)
4. Director: a tap on a failed or unavailable-but-connected phone clears its failure and tries again at once. Real-phone
   `start_timeout` 3 -> 6 s, `retry_after` 30 -> 10 s.
5. Output always on:
   - the engine always runs;
   - no show, or quiet: the chosen quiet source (logo, video, or black);
   - phones only stream during a show.
   - `output` is kept internally (hdmi+hls), and the UI selector is removed.
6. Start Show watchdog: re-send `rec_start` every 5 s (was 10) while a phone in the show is not recording. Show the
   phone's own reason on its tile.
7. Alerts: one line per phone problem, worst first.
   - Battery and time-left are merged ("battery 6% · ~20 min").
   - A phone `error` that repeats an alert (battery or storage) is dropped.
   - "not recording" shows only during a show, with the reason.
8. Sources: `assets/<band>/{logos,videos}`, each one a tile in a "Sources" row. Settings: `quiet_source`, defaulting to
   the first logo. Black is a built-in source.
9. `tools/sync_assets.py --band "Band AeBungus" --from <folder>`:
   - logo images (png/jpg) become 1080p logo clips;
   - videos become 60 s, 1080p, about 4 Mbps clips;
   - skips anything already done, then `pi_install.sh` copies them.
   - Now: LogoNeon + "Band A Video Backdrop".
10. Prototype cleanup:
    - setting `keep_recordings` (default off while prototyping);
    - at Stop Show, once every phone reports not recording, send `purge`;
    - a "Delete test recordings" button on the iPad as well.

## Verify
- Unit tests: Python and Android.
- Sim soak, 3 min.
- Deploy to the Pi, then install the APK on both phones (personal account).
- Live test with the owner:
  - Start Show, and both phones record;
  - taps cut within about 1 s;
  - quiet goes to the chosen source;
  - Stop Show, then purge.
