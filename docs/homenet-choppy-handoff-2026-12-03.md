# HomeNet viewers get choppy picture and sound (handoff, 2026-12-03 evening)

## SOLVED 20:33 (Opus): not the video code
- HomeNet viewers are served by the Pi's **own Wi-Fi** (QR = http://192.168.68.53/watch; the Pi routes 192.168.68.x out wlan0). They do not use the router's bridge.
- Up to last night the Pi joined the main mesh unit `b0:19:21:e5:b9:4b`. On both reboots today the main unit refused it
  (`ASSOC-REJECT status_code=16`), so it joined satellite `b0:19:21:e5:b0:cb`. "reader is too slow": 0 on Dec 1-2 and today before
  the reboot, 722 in the 19:00 hour after it.
- Fix: a NetworkManager profile `HomeNet-main` pinned to b9:4b (priority 20), with the plain `HomeNet` (priority 10) as fallback. Wi-Fi power save is off on both.
  Saved in `tools/pi_join_wifi.sh` (`PREFER_BSSID=`). After the fix: 0 stalls with a HomeNet viewer. The current video code (5618be2) is back on the Pi.
- Everything below is the pre-fix investigation, kept for the record.

## The problem (the owner's words and tests)
- Devices on **HomeNet** (the bridged Wi-Fi) get a bad live picture: "buffering forever", then a still image that refreshes now and then. The
  player says "Behind the Pi" sometimes; WebRTC delay swings from 0.4 s to 6+ s; "player buffer" 0.6 s when it is on.
- 2026-12-03 ~20:20: the owner moved the **good iPad** (normally on travel router Wi-Fi, fine there) onto HomeNet. It became just as bad.
  So it is **the HomeNet path, not the old iPad**. (The HomeNet iPad is 192.168.68.59, iOS 12.5.8 Safari 12; it also once said "server can't be found".)
- Devices on travel router Wi-Fi (192.168.8.x) were fine at that time. the owner: "It was working like last night or the night before for sure."
  His Mac (192.168.8.104, also has 192.168.68.56) looked choppy earlier today too.
- the owner's side note: the control-room video is sometimes ahead of the /watch picture on the same device (both use vsapp/ui/vendor/program.js). Not investigated.

## Network
- Pi 4: eth0 192.168.8.161 (cable to the travel router router, default route), wlan0 192.168.68.53 (HomeNet, about -58 dBm).
- travel router router (GL.iNet, 192.168.8.1) bridges to HomeNet through its wwan interface. HomeNet devices reach the Pi's 192.168.8.161 *through that bridge*.
- mediamtx WebRTC (WHEP :8889, API `localhost:9997/v3/webrtcsessions/list`) offers candidates from `webrtcIPsFromInterfacesList: [eth0, wlan0]` (tools/mediamtx/mediamtx.yml).
- Reach the Pi only through `stage_lighting/scripts/pissh.sh`; on travel router prefix `PI_HOP_SUBNET=192.168.8`. See memory pi-deploy-recipe.
- The lights' Health panel has a BRIDGE tile (band, signal) fed by the Pi asking the router over ssh: a lead for the link quality.

## What was measured (facts)
- The Pi's own program stream is clean: `ffmpeg -rtsp_transport tcp -i rtsp://localhost:8554/program` shows 30.3 fps, max gap 35 ms. The picture is never re-encoded (`-c:v copy`).
- HomeNet iPad session, measured on the Pi for 45 s after the revert: local candidate `host/udp/192.168.8.161/8189` (it goes through the bridge, not the Pi's Wi-Fi),
  about 10 Mbps sent, `rtpPacketsLost 0`, `outboundFramesDiscarded 0`, no "reader is too slow" lines. From the Pi's side the send looks healthy,
  yet the viewer is bad. Loss and jitter as the receiver sees them are NOT visible in those fields, so loss/jitter on the bridge hop is unmeasured.
- Earlier today (before any change), sessions routed over the Pi's wlan0 radio logged "reader is too slow, discarding 80 frames" about once a second
  (~7,700 frames in 25 min); cable sessions had ~3. The Mac was on the Wi-Fi route because it also has a HomeNet address.
- Each viewer pulls about 10-17 Mbps. Pi load 3.5-5.7 on 4 cores; mediamtx 24-31% with 1 viewer, 70-117% with 4. The Pi CPU lacks AES (software WebRTC encryption is the likely cost, unverified).
- The Pi rebooted about 19:09 on 2026-12-03 (uptime 50 min at 19:59).
- Sound side (separate, fixed): the mixer capture buffer was 48 ms and overflowed, causing 2.07 s read pauses; now `latency=0.25` (stage_lighting 664cca9, deployed, dry counter flat for minutes).

## What was tried and the result
1. Lights: mixer capture buffer 250 ms (664cca9): fixed the 2 s sound gaps; did not fix the picture.
2. Video: mediamtx offers `[eth0]` only when a cable is up (dbcf7bd). **This cut the HomeNet iPad off completely** (sessions died "deadline exceeded while waiting connection"). Reverted (5618be2) and reinstalled. Odd: after the revert the iPad connected over the *eth0* candidate, so why `[eth0]` alone failed is unexplained. Do not repeat this change without understanding that.
3. Bisect started. Step 1: only the old `program.js` (before 79e52f6, Wed 21:02): iPad still bad (too close to HEAD to mean much).
   Step 2: **the whole video app at b383277 (Tue 23:21) is installed on the Pi right now.** the owner's swap test (good iPad on HomeNet: still bad) ran while that old version was installed. So it was bad on Tuesday-night code too, which points away from the video code and toward the network path or the Pi/router state. Not yet conclusive.
4. **The Pi currently runs b383277's video code. Put the current code back** (Mac working copy on main, clean, then `PI_HOP_SUBNET=192.168.8 tools/pi_install.sh --sd-storage --drives --multitrack`) once the test is over. The Mac working copy is on main (5618be2).

## Commits (local, signed, NOT pushed)
Video: 5618be2 (revert), dbcf7bd, 5f5facb, acdb547, 36a19f4, bee50d0, f395b18, e4b394d, 7983c7c, aca12db, 79e52f6, 83dc4f9, f1a3584, 10e4963, 83a95b5. Lights: 664cca9, 64d3d39, 205c624, 1f216cd.

## Recent changes that could matter (Mon-Thu), for a bisect
- Mon: 7c64676 (picture no longer waits ~0.5 s for the sound; mux lag reading), 0ee3aca (mux target 0.05, SRT 80 ms), 1ef4c78.
- Tue: c93ba47 (CPU priorities), 4f6bd27 (title cards), b383277 (splitter ~1/3 CPU).
- Wed: 79e52f6 program.js noPicture/HLS fallback, 5f5facb alarm removal, shared audio map steps (lights + video).
- Thu: 664cca9 lights capture buffer; dbcf7bd and its revert.
Nothing found yet that touches the path from mediamtx to a HomeNet viewer.

## Ideas not yet checked
- The bridge itself: router CPU/memory, wwan band and signal, router log; did the router or the HomeNet access point (channel) change since last night? The Pi rebooted today: did the router/bridge change too (new DHCP address, band)?
- Packet loss and jitter from the viewer's side: have the viewer's page report `getStats()` (packetsLost, jitter, jitterBufferDelay, framesDropped) from a HomeNet device; the Pi cannot see this.
- Does the same picture over **HLS** (TCP, `/program/index.m3u8`) play fine on HomeNet? If so, UDP over the bridge is the problem and an HLS fallback for HomeNet viewers (plan change 4) is the pragmatic fix.
- A plain UDP test (iperf3) Mac(HomeNet) -> Pi at ~10 Mbps: loss through the bridge?
- Why `[eth0]`-only failed for the HomeNet iPad (ICE candidates, the router's NAT/bridge rules for UDP 8189).
- mediamtx per-viewer cost (software encryption); a 720p lower-rate rendition (plan change 5).

## Hands off / rules
- Do not touch showaudio.py, the relay pump, AudioMux internals or engine.py audio. No push. No "desk" wording in UI or new text.
- Opus helpers are read-only investigators; the owner approves any deploy. Check `curl localhost:80/state` -> `show: False` before any restart.
- Plan file for this thread: /Users/the owner/.claude/plans/i-want-to-start-toasty-bentley.md (changes 3, 4, 5 not started).
