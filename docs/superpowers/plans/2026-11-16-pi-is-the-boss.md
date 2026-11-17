# The Pi is the boss (Release 0.17, 2026-11-16)

the owner: "The point is to record when the pi says record, and stream when the pi needs streaming. They are independent to a big
degree, and the pi manages. Even if the phone's screen turns off (which it should to save power), everything should still work.
Even if someone switches apps it should still work." Decisions: no Start/Stop button on the phone; a phone that can't find the Pi
waits (does not record on its own); a phone that joins late during a show starts recording; WebRTC preview on the iPad.

Found in the 18:14 power cut: the Pi came back with the show still on, but the phones (and the Mac) had moved to HomeNet,
which can't reach 192.168.8.x, so they never came back.

## Server (vsapp)
1. Every reply says `record: true|false`, the state the Pi wants, not a one-shot command. It is true while the show is on and
   the angle is enabled and not idle. A phone that reconnects (after a Pi reboot, a wifi drop, or an app restart) does the right
   thing from the first reply. A Stop Show that a phone missed is applied when it comes back. New phones ignore
   `rec_start`/`rec_stop` commands; old ones still get them.
2. A long-poll answers at once when `record` changes (Start/Stop Show reaches the phones in under 100 ms).
3. WebRTC preview: MediaMTX (v1.21.2, its own systemd unit, so it stays out of vsapp's memory cap) on the Pi. The engine gets
   a `webrtc` sink: `ffmpeg -c copy` of the program to `rtsp://127.0.0.1:8554/program`. The iPad plays it with WHEP from
   `http://<host>:8889/program/whep` (~0.3 s). HLS stays as the fallback and for /watch.

## Phone (APK 0.17, install with `--user 0` only)
4. Follow `record`: start when true and not recording (at most every 5 s), stop when false. A missing `record` (an old
   server or no server) changes nothing, so a recording never stops because the Pi died.
5. No Start/Stop button. A big status line: recording or standing by, whether host.local is connected, and why not
   ("host.local not found: is this phone on travel router wifi?").
6. Works with the screen off and in the background:
   - a partial wake lock and a low-latency wifi lock while the app runs;
   - ask once for the battery-optimisation exemption (the phones sit still, so Doze would cut the network);
   - all traffic goes over wifi even when that wifi has no internet (the venue). Without this, Android sends it to
     mobile data or another network.
   - The screen is no longer held on, so it times out normally.

## Verify
- Python and Android unit tests.
- Deploy, and install on both phones.
- Live:
  - Start Show with both phones locked: both record.
  - Restart the Pi: the phones keep recording and come back.
  - Stop Show: they stop.
  - Switch apps: still works.
  - Measure the WebRTC preview delay against HLS.
