# host.local — angle diagnostics, control and smart switcher

## What it is
One small web service (`vsapp/`, port 9200, name `host.local`) that runs on the stage Pi (and on the Mac for development) next to
`vsswitch/`. The iPad opens it. It is first a **diagnostics board** for every phone (works with no streaming at all), then an
**angle selector**, then a **mode switch**, then an **auto director**. Separate from stage_lighting/host.local; it only *reads*
lights' `/state` for audio levels.

## Rules (decided with the owner)
1. Phones keep the 4K file as the safe copy. **The server never stops a recording unless a person tapped Stop** (one-shot
   command). A server restart or a lost connection changes nothing on a phone.
2. Phones never need an inbound port. They POST a status every ~5 s and read commands from the reply.
3. Angle names, bands and logos live here, not on phones. A new phone appears by itself as "Pixel 8a" and can be renamed.
4. Everything shown is 1280x720 30 fps H.264 (1 s GOP) so cuts need no re-encode.
5. Output modes: `hdmi`, `stream`, `both`, `neither`. `neither` = pure diagnostics (nothing decoded, phones told not to stream).
6. Phone modes (per angle): `record_stream` (default), `record` (record only: no stream, snapshots only), `idle` (not recording).
7. Smart pieces are layered on a pure "brain" with tests; the iPad can always override (Manual / Hold).

## Uplink protocol (phone -> server)
`POST http://host.local:9200/api/phone/report` JSON, every 5 s (2 s while the app is in the foreground):

```
{"id":"pixel8a-3f9c","model":"Pixel 8a","app":"0.12",
 "battery_pct":82,"charging":false,"minutes_left":214,       // minutes_left: from drain rate, null until known
 "temp_c":36.5,"thermal":0,                                   // PowerManager thermal status 0..6
 "free_gb":41.2,"storage_minutes_left":105,
 "wifi_rssi":-58,"wifi_mbps":433,
 "recording":true,"rec_seconds":642,"streaming":true,"stream_ok":true,"zoom":1.0,
 "tilt_deg":2,"orientation":"landscape",                      // tilt = angle off the orientation at Start
 "error":null}
```
Reply: `{"ok":true,"stream_to":"192.168.8.161:9001","stream":true,"snapshot_every":60,"commands":[{"cmd":"rec_start"}]}`

* `stream_to` is assigned by the server per phone (one SRT listener port per angle) — the phone only knows the server address.
* `stream` is the *desired* streaming state (true when mode is `record_stream` and output is not `neither`).
* Commands (one-shot, delivered once): `rec_start`, `rec_stop`, `zoom` {value}, `snapshot`, `set_snapshot_every` {seconds}.
* `POST /api/phone/snapshot?id=ID` body = JPEG (<= 120 KB). Sent every `snapshot_every` s (0 = off) and on `snapshot` command.
  Taken from the always-running 720p preview encoder path, so it works with streaming off and never touches the 4K recorder.

## iPad API
`GET /state` (poll ~1 s): phones (all diagnostics + alerts + last-seen age), angles, what is on screen, brain status, audio.
`POST /api/pick {angle}` (Manual) · `/api/auto {on}` · `/api/hold {on}` · `/api/output {mode}` · `/api/angle {id, name, mode, audio_channels, enabled}` ·
`/api/cmd {id, cmd, ...}` (queued for the phone) · `GET /snapshot/<id>.jpg`.

## Alerts (computed server side)
battery low (<20% unplugged, <10% red), time left < 30 min, hot (thermal >= 2 or temp >= 40 C), storage < 10 GB / < 20 min, Wi-Fi weak
(rssi < -75), **tipped over** (tilt > 25 deg), not recording, stream down while it should be up, **no contact** (> 15 s, red > 45 s).

## Engine
Sources: `phone` (SRT via restartable ffmpeg `-c copy`), `clip` (looping TS file: logos, canned loops), later `usb`.
Switcher (vsswitch.core) cuts only at keyframes; modes AUTO (rotate phones every N s), MANUAL (pick), HOLD; an *override* source
wins over everything (silence -> band logo) and a *fallback* source is shown when no phone is live. Output sinks fan out the single TS:
HDMI player (mpv/ffplay), later RTMP.

## Brain (pure, tested)
* Silence: `audio_no_signal` or all channels under threshold for N s -> show the band logo; leaves at the next keyframe when sound returns.
* Smart: each angle lists mixer channels; the loudest angle (with hysteresis + min hold) wins. Mixer levels come from
  `GET http://localhost:9000/state` (stage_lighting) so the USB mixer is opened only once.

## Not tonight
Presets ("times" of the show), Drive pull, stream-out to the web, border/logo overlay (needs re-encode), USB camera.

## v2 (Release 0.14, decided 2026-11-16): control room first, on-demand streaming

Plan: `/Users/the owner/.claude/plans/i-want-to-start-toasty-bentley.md`. **The iPad control room is the product.** Get the dumb pipe
working end to end, then add features.

- **The Director** (`vsapp/director.py`, pure) is the one brain. It takes the mode, interval, tap, hold/release, silence, Smart's
  choice, the available phones and what the switcher shows. It returns the target, the next angle (prewarm), the set of phones
  that should stream, the held angle and the failed angles. The vsswitch Switcher always runs "manual" and just executes.
- **Rules:**
  - **Auto** cycles every N s and starts the next phone 2 s early.
  - **A tap** cuts. In Auto/Smart it holds for one interval, then cycling resumes. In Manual it stays.
  - **A hold** lasts while the finger is down and springs back on release. The phone starts when the finger lands; a release
    within 350 ms counts as a tap (`/api/release {keep:true}`).
  - **Silence** freezes the rotation under the logo.
  - **Smart** follows SmartPicker and needs multitrack levels. It is greyed out otherwise.
  - **Make-before-break:** the old phone streams until the new picture lands, plus 1 s.
  - **Failures:** an angle that does not land within 3 s, or an on-air angle that stops showing for 3 s, is skipped for 30 s.
- **Long-poll:** `POST /api/phone/poll?wait=4` carries the same body and reply as `report`.
  - It answers at once on a command, when the phone is wanted on or off air, or (at most every 2 s) when the phone's own
    streaming state disagrees.
  - The reply adds `size` (1080p|720p) and `srt_latency_ms` (120).
  - The command `keyframe` is sent when cutting to a phone that is already streaming.
- **Phone (0.14):**
  - It long-polls, falling back to report on a 404.
  - Snapshots run on their own thread.
  - The stream is 1080p (6 Mbps) by default, set when the camera starts, never mid-recording.
  - SRT latency comes from the server; reconnects back off from 300 ms to 5 s.
  - There is an adb `--es server` extra.
- **Outputs:**
  - HDMI through the mpv low-latency presets (`--hdmi mac|pi|pi2`).
  - HLS (`ffmpeg -c copy`, 1 s segments, in RAM on the Pi) at `/program/index.m3u8`, used by `/watch` (hls.js vendored) and the
    iPad program view.
  - `/api/addresses` for the Watch sheet.
- **Show log:** `showlog.jsonl` next to `settings.json` (show, cut, hold).
- **Later, with sockets already there:**
  - mixer audio to the TVs (a stage_lighting tap, which needs the owner's OK), muxed in the outputs with `audio_delay_ms`;
  - LL-HLS/WebRTC;
  - Smart zoom regions;
  - phone crop/hold-to-zoom;
  - the priority button;
  - internet stream-out;
  - QR codes.
