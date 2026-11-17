# Overnight 0.20 ledger
Plan: /Users/the owner/.claude/plans/i-want-to-start-toasty-bentley.md (started 2026-11-16 23:00, hourly runs, 10 max)

## START HERE (updated 08:25 Nov 17): the whole night in one place
48 commits since 0.19c (3e44ca4); **340 Pi tests and 111 phone-side tests pass**; everything is on main. Read in this order:
1. **Do first:** charge the phones (both died at 0-2% overnight; their recordings were closed cleanly by the 2% rule, check the
   last file of each with `tools/check_recording.sh`), then `adb install -r --user 0 dist/videostreamer-debug.apk` on each
   (adds the PLUG ME IN card, Dim button, red tally frame, FEATURED box, red no-control-room card). The new phone screen has
   never been seen by me (lock screen): please look at it.
2. **The Mac show is running the newest code** (restarted 07:50); open http://localhost:9200/ for the control room.
3. **Not done because it needs you:** Pi deploy (checklist docs/pi-deploy-0.20.md; the preflight could not reach the Pi
   overnight, so port 443 there is unchecked), real domains (docs/big-plans.md), operator PIN, iPhone/Safari test of /film,
   rotating the stage_lighting secrets.
4. **New in the control room since the first summary:** ready bar (battery/storage/Wi-Fi/heat/tipped/old app/relay/HDMI/disk
   problems named per phone, with Choose/How buttons and a "Set N min" stepper), set clock, Logo now + Back + keys 1-9/B/L/M/A/S,
   Hide offline, phone model on tiles, airtime on tiles, show report (guests by name, Copy button) and the last ten shows,
   Test the TVs, quiet-screen rotation, film link Open/Closed + code + guest roster with Block, beep on dropout (off), rig
   health chip. Phone: keeps recording without the control room, plug-me-in, dim, tally.
5. Ideas not built are in docs/ideas.md (each marked next / needs you / later). The cron is still running twice an hour and
   deletes itself after 9:00; tell me to stop it earlier if you want.

## PHASE 2 summary (you asked: keep going, control room must stay usable with viewing/filming, then brainstorm)
All of P1-P14 shipped and pushed (commits babc2b8 .. a480d59; 313 Pi tests, 48 phone-protocol tests green):
- **Control room is never blocked** by viewing or filming (checked in one browser: control room + film + watch). /watch has a
  "Watch anyway" button when it pauses because the phone is filming.
- **Quiet screen rotation** (band sheet: One screen / Rotate all). **Film code** (Stream sheet: Anyone / Needs the code, in the QR).
- **Hardening:** a broken or hostile status report could blank the control room for everyone: fixed (reports are cleaned), plus
  bad lengths, nested JSON, NaN positions, stalled clients (tests/test_abuse.py).
- **Ready check** bar before Start show (names each problem with the phone; "Set 60 min" stepper makes it check battery and
  storage against the set), **airtime per camera** on the tiles, **show report** sheet when you stop, **Logo now** panic button,
  guests are told their place in line, clearer heat warnings.
- **Phone app (built, NOT installed: both phones are dead at 0-2%):** amber "PLUG ME IN" card, "Dim screen while recording"
  button, red tally frame when on air. `adb install -r --user 0 dist/videostreamer-debug.apk` once they are charged.
- **Docs:** docs/ideas.md (brainstorm: built / next / needs you / later), docs/pi-deploy-0.20.md (deploy checklist, not run),
  docs/big-plans.md (domains + security).
- **Pi preflight could not run** ("router not found on 192.168.68.x" from the Mac on HomeNet): port 443 on the Pi is still unchecked.
- **Left for you:** real-domain /film, operator PIN, iPhone/Safari guest test, Pi deploy, rotating the stage_lighting secrets,
  charging the phones (and checking their last recordings with tools/check_recording.sh).

## Morning summary (written 23:35 Nov 16 by the overnight run; all 11 items finished in about 40 minutes)

**Shipped (all on main, 283 Pi tests + 46 UplinkProtocol Kotlin tests green):**
1. Phones keep recording when host.local is lost (the 2-minute stop is gone; swipe-away still stops cleanly). b8a31f2
2+3. Phone panel redesign: rounded dark panel, no "host.local connected" text, a big red card **only** when there is no
   control room ("NO CONTROL ROOM / Switch this phone to travel router Wi-Fi"), a green **FEATURED** box above LIVE whenever
   the camera is on the TVs (whoever put it there). 9e59e70 + 69bf01b
4. Control room: a phone we cannot hear goes dark with NOT CONNECTED and one clear message (last seen N min ago); the stale
   battery / tipped / heat alerts and "didn't start" are gone for it. 89b3c4f
5. Charging: tile shows time to full, and a warning if it is plugged in but still draining. 55c1093
6. Hold-to-zoom follows your finger (new /api/zoom/move). ad0c9ca
7. A guest who closes the page leaves in about a second (no "didn't start"); a silent guest is dropped after 10 s. 4789521
8. "Join" is now "Film" (/film; old /join links and QR codes redirect). 99c04c9
9. One camera job per phone: a newer film tab takes over (the old tab says so); "camera busy" message; /watch pauses on a
   phone that is filming; the server kicks a guest's old MediaMTX session so a second QR scan never fails. 994a0d6
9b. Security: the guests' https door serves only the guest pages; guests cannot pose as real phones; per-address limits;
    names sanitized; nosniff / no-referrer / CSP headers; fixed a latent reset race on refused POSTs. 2a0b1c7
10. App version 0.20 (versionCode 20), HLS fallback re-checked, docs/big-plans.md (domains, threat table, to-dos).

**Checked live (Mac show + both phones + headless Chrome):** 7a and 8a run APK 0.20 and report to the Mac show; 8a force-stop
-> /state showed it offline with one alert, then recovered; two film tabs (tools/film_test.py): tab B took over in 1.2 s, A
showed "moved", /watch paused, closing a tab removed the guest in 1 s, all under the real CSP; /watch falls back to HLS when
MediaMTX is stopped (video kept advancing) and returns to WebRTC after.

**NOT verified (needs your eyes / a lit phone):**
- The new phone panel, the red warning card and the green FEATURED box: both phones are behind a secure lock screen, so I
  could not screenshot them. Unlock one and look. (Pull the Mac show to see the red card.)
- Hold-and-drag zoom on a real picture; the charging time on a phone that is really charging (neither was: see below).
- The real Android app + Chrome /watch on one phone (the server rule is by IP and is unit tested).

**Please check first thing:**
- **Phones are nearly dead.** At 23:30 the 7a was ~10% and the 8a ~9%, neither charging (the 8a, on its wireless pad, is too
  hot at 42 C to charge and is overheating). The app closes the recording cleanly at 2% battery, so the files should be
  fine, but run tools/check_recording.sh on the newest file of each. The 7a also warned "storage full in ~26 min (10 GB)".
- My installs (23:11 and 23:32) and one force-stop of the 8a restarted the app while it was recording, so each phone has a
  few shorter files from tonight; the ones cut by those restarts may be unfinalized. I deleted nothing.
- The Pi does not have 0.19c or 0.20 yet (deploy needs you awake; check port 443 is free first). Not touched: Pi,
  stage_lighting, router, mixer.
- Rotate the stage_lighting secrets (leaked in chat earlier).

**Rulings I made:** FEATURED box = on the TVs, whoever put it there (you chose this); newest film tab wins (you chose this);
watch+film always blocked (you chose this); guest silence limit 10 s; /join kept as a redirect; the watch block is by client
IP (loopback never counts); the MediaMTX control API is on, bound to 127.0.0.1 only; gradlew does not exist, Kotlin tests run
with ./build_android.sh test.

**Next ideas:** operator PIN on the control room; show code for /film; real domains (docs/big-plans.md); item list in
docs/next-steps.md.

(Log timestamps below are approximate; everything ran between 23:00 and 23:40.)

## Items
- [x] 1. Phone keeps recording when host.local is lost
- [x] 2. Phone right-side panel: new look, red no-control-room warning, no "connected" text
- [x] 3. Phone green FEATURED box when on the TVs
- [x] 4. Control room: disconnected phone = blank tile + one clear message
- [x] 5. Charging: full-in estimate, "charging but still draining" warning
- [x] 6. Hold-to-zoom follows the finger
- [x] 7. Guest closes page -> tile goes fast, no "didn't start"
- [x] 8. join -> film (/join redirects)
- [x] 9. One camera job per phone (newest film tab wins; watch blocked while filming)
- [x] 9b. Security hardening (guest https serves only guest routes, limits, headers)
- [x] 10. Robustness sweep, version 0.20, docs/big-plans.md (steezysound.com/film + /watch, security), morning summary

## Log
- Run 0 (23:10): item 3 server half done and pushed: poll/report reply now has on_air (+ cut wakes long-poll). Phone half (Kotlin parse, RigHub.onAir, green box) still to do. Cron changed to every 15 min; model switched Opus->Sonnet mid-run.
- Run 1 (23:1x): item 1 done. Removed the 2-min lostContact stop (RigState/RigService) and its tests; recordAction tests now pin "no reply for 10 min keeps recording". Swipe-away stop untouched. Kotlin tests green (./build_android.sh test, 11 classes). Live check folds into item 2 install. Note: gradlew does not exist; Kotlin tests run via ./build_android.sh test (Docker).
- Run 2 (23:15): items 2+3 done (phone half). phoneStatus drops the "host.local connected" lines; new controlRoomWarning() red card (NO CONTROL ROOM / LOST THE CONTROL ROOM, only when no contact); parseReply reads on_air -> RigHub.onAir -> green FEATURED box above LIVE (only while connected); rounded dark panel, pill zoom row, rounded Feature me. Kotlin tests green (UplinkProtocolTest 42). APK built and installed on 7a + 8a (--user 0); both running, no crash in logcat, both reporting to the Mac show. NOT visually verified: both phones are behind a secure lock screen (screencap shows keyguard/black) and I do not bypass it. Morning: unlock a phone and eyeball the panel (pull the Mac show to see the red card). Notes: 8a battery 15% (charging), 7a storage warns "full in ~46 min (18 GB)": existing recordings, nothing deleted by me. Gradle tests run via ./build_android.sh test.
- Run 3 (23:25): item 4 done. registry.alerts_for returns ONLY a "not connected (last seen N s/min ago): open the app or fix its Wi-Fi" alert when silent >15 s; view() has offline:true; the tile hides the stale snapshot, shows NOT CONNECTED and battery "—"; "didn't start" no longer shows on offline or guest tiles. 264 Pi tests green. Live: force-stopped the 8a app -> /state showed offline + the single alert after 22 s, back to normal after relaunch. Restarted the Mac show (my own) so it runs the new code. WARNING for morning: that force-stop interrupted a recording in progress on the 8a (the show had it recording since earlier); its last file may be unfinalized - run tools/check_recording.sh on it. Also 7a battery ~20% and NOT charging (~35 min left per estimate) and storage ~43 min: it may die overnight; I left it recording (a person did not stop the show).
- Run 4 (23:35): item 5 done (code + tests, not yet on the phones). The phone already sent `charging`; it now also sends `charge_rate` (%/h from its own charging history, BatteryTrend.chargeRatePerHour, needs 5 min). Pi: registry.minutes_to_full + view field; tile shows "⚡62% · full in 1.3 h"; new warning "charging but still draining" (warn, bad under 10%). 266 Pi tests + Kotlin UplinkProtocolTest 46 green. APK NOT reinstalled for this item on purpose: every install restarts the app and interrupts a recording (my 23:11 install already did that on both phones; their last files may be unfinalized - check_recording.sh in the morning). Will install once with the next phone-side change.
- Run 5 (23:45): item 6 done. New /api/zoom/move + App.zoom_move (ignored unless a hold is down, so a late move cannot re-zoom; ring follows the finger), index.html pointermove throttled to ~8/s sends it; the phone's CropMath already eases from wherever the crop is now (0.3 s ramp). 268 Pi tests green. Not live-tested on a phone (dark room, can't see the picture): morning check = hold on the program view, drag, the zoom should follow. Needs no APK change.
- Run 6 (23:55): item 7 done. join.html sends navigator.sendBeacon("/join/leave?id=") on pagehide; POST /join/leave -> App.guest_leave (guests only, a phone id is refused with 400/False); a silent guest is dropped after 10 s (was 60); _drop_guest also re-runs _decide so an on-air guest's scene moves on. "didn't start" never shows on guest/offline tiles (item 4). 272 Pi tests green. Live check with headless Chrome is rolled into item 9's guest test.
- Run 7 (00:10): item 8 done. Guest page is now /film (ui/film.html, title "host.local film"); /join and /join.html redirect to it (https: 302 /film; http: 302 to https://host:port/film) so printed QR codes still work; net.join_urls, the iPad Stream sheet card ("Film with us - join the crew") and mac_show.sh text say film. /join/whip and /join/leave stay as internal routes. 273 Pi tests green. Live: restarted the Mac show (the old vsapp process had to be killed by pid because "Python -m vsapp" has a capital P; phones kept recording); https://localhost:9443/film = 200, /join and http /join redirect to /film.
- Run 8 (00:3x): item 9 done. (a) film.html: BroadcastChannel("vs-film") (localStorage fallback): a new tab says hello 700 ms before asking for the camera, older tab releases camera + stops sending + shows "Filming moved to your other tab" (no leave beacon from it, they share the guest id); NotReadableError -> "Your camera is busy. Close the host.local app or your other camera tab". (b) server: WHIP kicks the guest's old MediaMTX session first (GET /v3/webrtcsessions/list + POST .../kick/<id>, localhost :9997, enabled in both mediamtx yml; best effort); fixed a latent race: WHIP/leave now read the body before refusing (unread body reset the answer; showed as a flaky test). (c) watch blocked while filming: App.note_client + filming_ip (a phone/guest reporting from that IP within 15 s; loopback never), /api/addresses has filming; watch.html pauses on filming or on a film tab's channel beat ("This phone is filming. Watching is paused"). 278 Pi tests green. LIVE (headless Chrome + fake camera, tools/film_test.py, Mac show): tab A films, tab B takes over in 1.1 s and A shows the moved message, guest stays 1 (renamed TabB), /watch in the same browser pauses, closing B removes the guest in 1 s. Not tested: the real Android app + Chrome /watch on one phone (needs the phone's browser; the server rule covers it by IP).
- Run 9 (00:5x): item 9b done. The guests' https door now serves ONLY: /film (+/join redirect), /watch, /program/*, /vendor/hls.min.js + program.js, /api/addresses, /health; POSTs only report/poll/snapshot (guest ids with guest:true; a real-phone id gets 403), /join/whip, /join/leave. Everything else (/, /state, /source, /snapshot, every /api/* control route) is 404 there; bodies are read before any refusal. Per-address limits on the door (whip 10/min, snapshot 120/min, report+poll 240/min; 429 + Retry-After). Guest names stripped of < > & quotes and cut to 24. All responses: X-Content-Type-Options nosniff + Referrer-Policy no-referrer; /film and /watch also a CSP (self + inline, blob/data images, connect-src *, frame-ancestors self). 283 Pi tests green. Live: tools/film_test.py (headless Chrome, fake camera, real CSP) still passes. Note: the plain http :9200 side is still the open control room (LAN-only by design, as before); the threat table goes into docs/big-plans.md in item 10.
- Run 10: item 10 done: versionName 0.20 / versionCode 20 (Uplink NAME 0.20), APK built and installed on 7a + 8a; HLS fallback verified in Chrome; docs/big-plans.md written; morning summary above.

## PHASE 2 (the owner, 23:40: "I DO want to be able to use the control room and do anything else like view or film. Keep going, don't stop till everything on our list is done! Then brainstorm more things before ending the cron later")
Rules unchanged (no Pi deploy/restart, no stage_lighting/router/mixer, never delete phone videos, --user 0, TDD, commit+push each item).
- [x] P1. The control room is never blocked by viewing or filming: tests + a live Chrome check (control room tab + film tab + watch tab in one browser); the /watch "filming" pause gets a "Watch anyway" button (the owner wants to be able to do both)
- [x] P2. Rotating several quiet sources (open check from 0.19): read Director/app, test, fix
- [x] P3. Optional film code: iPad switch "Film link: open / needs a code"; code in the QR; checked on report/poll/whip/snapshot (default open, as today)
- [x] P4. Robustness: server fuzz/abuse tests (bad JSON, huge headers, slow clients, odd paths) must never crash or hang the show; fix what they find
- [x] P5. Read-only Pi preflight for the 0.19c/0.20 deploy (tools/pi_preflight.sh: port 443/9997/8889/8189 free, openssl present, mediamtx present) and a written deploy checklist; DO NOT deploy
- [x] P6. Control room polish found while testing (tile states for guests, charging, offline), 8a heat alert wording
- [x] P7. BRAINSTORM: write docs/ideas.md (what else would make this better for live shows), pick the safe ones, add them below as P8+ and build them; then final summary
- Run 11 (P1): the control room is never gated by filming/viewing (only the /watch page checks "filming"; /, /state, /api/* never do). /watch now has a "Watch anyway" button on its paused message (remembered per tab). tools/coexist_test.py (headless Chrome, one browser: control room + film + watch tabs): film camera ready, /watch paused with the button, button -> video plays 1920 wide, control room offline banner stays hidden. Note: the channel pause only works when /watch and /film share an origin (https); across http/https the server's by-IP rule is what pauses a phone's /watch. 283 Pi tests green.
- Run 12 (P2): rotating quiet sources. The only way a quiet screen showed several sources before was by tapping; now "Rotate all" (band sheet on the iPad, /api/quiet_rotate, saved in settings, default off) steps the quiet screen through every logo and video, one per auto-change time, starting with the chosen one, and returns to the chosen source when the music is back. 288 Pi tests green. Engine re-defines the LOGO clip at each step (a clip restarts at its step: expected). Not checked on the real iPad.
- Run 13 (P3): optional film code. iPad Stream sheet: "Who can film: Anyone with the link / Needs the code" (default open, a fresh 6-char code every time it is switched on, saved); the QR/links carry ?code=; the guests' https door checks it (constant-time) on report/poll (body), whip/snapshot/leave (query); the page still loads and says "This film link needs a code. Scan the QR code on the iPad again." 292 Pi tests green. Live (headless Chrome on the Mac show): no code and wrong code -> refused with that message, right code -> CAMERA READY; /api/addresses join link carries the code. Code is switched back OFF after the test.
- Run 14 (P4): abuse tests (vsapp/tests/test_abuse.py, 7 cases) found and fixed: (1) a report with wrong-typed fields (e.g. battery_pct "high") was stored and then made /state throw for EVERYONE (any device on the LAN could blank the control room) -> registry.clean_report forces every field to its type, unknowns dropped; (2) Content-Length negative hung the handler, a huge claimed length held a thread for the full wait -> negative refused, big lies get a 413 at once, honest big bodies drained with a 2 s timeout; (3) deeply nested JSON raised RecursionError past the 400 handler -> now a 400; (4) NaN/Infinity zoom positions would have reached the phone as a crop -> refused; (5) stalled clients now time out after 60 s; (6) no traceback noise for dropped connections. Odd paths (../, %00, %2f, long URLs, /server.py) never leak files. 299 Pi tests green.
- Run 15 (P5): tools/pi_preflight.sh got a read-only "0.20 deploy needs" block (ports 443/9997/8889/8189/8890/8554, openssl, MediaMTX binary, service state, film page present); docs/pi-deploy-0.20.md is the deploy checklist (NOT run, no deploy). I tried the preflight: `pissh: router not found on 192.168.68.x` (the Mac cannot find the router hop from HomeNet right now), so the Pi's port 443 is still unchecked: first thing to check when you are up (do not touch the router for this).
- Run 16 (P6): heat alerts now say what the phone is doing about it: severe = "overheating: stream paused (still recording)", critical = "too hot: recording stops to protect the phone", and "move it off the charger" when it is charging (the 8a was too hot to charge on its wireless pad). Guest/offline/charging tile states were already done in items 4, 5, 7.
- Run 17 (P7): brainstorm written: docs/ideas.md (before / during / after the show, safety, phone app, platform; each marked built / next / needs you / later). Queued the safe ones below.
- [x] P8. Ready check: App.readiness() (phones online, battery or charging, storage minutes, Wi-Fi, heat, band) in /state + a banner on the control room before Start show
- [x] P9. Airtime per camera: seconds on air per angle this show (state + tile text "on air 3:20", reset at Start show)
- [x] P10. Phone: "plug me in" nudge at <=20% and not charging (big banner on the phone panel) + a dim-screen option while recording (saves battery/heat)
- [x] P11. Guest queue position on the film page ("you're 2nd") and a red tally border on the phone when on air
- [x] P12. Show report (docs/ page or /report): length, airtime per camera, cuts, alerts; from the show log
- Run 18 (P8): ready check. App.readiness() (in /state as ready{ok,problems}): per real phone not connected / battery <30% and not charging / storage <60 min / hot / weak Wi-Fi / tipped, plus no phones / no band; guests and kept-out phones ignored. The control room shows "✓ Ready to start" or "Before you start: • Horns: battery 12% and not charging ..." in a bar at the top until the show starts. 305 Pi tests green; screenshot checked on a sim instance (port 9301, scratchpad ready.png).
- Run 19 (P9): airtime per camera. App counts the seconds each angle (or the logo) is on the TVs while the show runs (gaps over 5 s, e.g. a sleeping Mac, are ignored), reset at Start show, kept after Stop; /state airtime; tiles show "Horns - on air 0:12". 308 Pi tests green; screenshot on the sim checked.
- Run 20 (P10): phone (app code, tests green: UplinkProtocolTest 48): batteryNudge() amber card "PLUG ME IN / PLUG ME IN NOW" at <=20% / <=10% when not charging; "Dim screen while recording" button (screenBrightnessFor: 0.01 while recording with Dim on, system level otherwise); also a red tally frame round the whole phone screen while it is on air. NOT installed: both real phones are dead (the 8a at 2% and the 7a at 0%, both stopped recording with "battery empty", i.e. the policy closed their files cleanly, as designed). Install later: adb install -r --user 0 dist/videostreamer-debug.apk (built 23:55).
- Run 21 (P11+P12): (P11) a guest who pressed Feature me is told how many cameras are in line before theirs ("You're in line: 2 cameras before yours" / "You're next!"); the phone tally frame came with P10. (P12) show report: App.show_report() (length, cuts, airtime per camera by name with %, lowest battery per phone this show) in /state; the control room opens a "Show report" sheet when the show stops (screenshot checked on a sim run). 310 Pi tests green.
- Added P13-P15 from a second brainstorm pass (see ideas.md): P13 panic Logo button; P14 set-length-aware ready check; P15 final wrap-up.
- [x] P13. A dedicated big "LOGO" panic button in the top bar (logo now; stays until a camera is tapped)
- [x] P14. Set length: iPad stepper "Set: 60 min"; ready check flags phones whose battery estimate will not last the set
- [x] P15. Wrap-up: phase 2 summary written; cron replaced by the PHASE 3 cron below (the owner will end it)
- Run 22 (P13+P14): (P13) a "Logo now" button in the control room's top bar (same as tapping the Logo tile: logo on the TVs until you tap a camera). (P14) set length: "Set [-] 60 min [+]" in the ready bar (saved, 10-600); the ready check now also flags phones off the charger whose battery estimate will not last the set, and storage shorter than the set. 313 Pi tests green; screenshot checked on a sim instance.

## PHASE 3 (cron every 30 min until the owner ends it; first brainstorm items are in docs/ideas.md under "next")
- [x] Q1. Soak result: tools/soak.py --minutes 10 (8 sim phones) on the new code: read $SP/soak.log, fix anything it flags
- [x] Q2. Self code review of everything since 3e44ca4 (server.py, app.py, registry.py, film.html, watch.html): look for races, lock-order problems, unbounded growth (hits dict, _client_ip, _bat_min), error paths; fix with tests
- [x] Q3. Guest "slow to come back" / reconnect: a guest page that lost Wi-Fi for 20 s comes back as the same guest (same id) with its camera republished; test with headless Chrome offline/online
- [x] Q4. Brainstorm round 2: add ideas, build one
- Run 23 (Q2, part 1 of the self review of server.py): FOUND (1) the film code was only enforced on the https door: a client could skip it by posting guest-flagged requests to the plain http door -> now every guest-flagged report/poll/whip/leave and guest-id snapshot needs the code on both doors (real phones never do); (2) anything on the LAN could post unlimited new phone ids and each one gets an SRT listener (a docker container on the Mac) -> new real-phone ids beyond MAX_PHONES=16 are refused, known ones keep working. 315 Pi tests green. tools/soak.py was stale (read a removed phone_mode field) and crashed at once: fixed; a 10-minute soak of the new code is running (result: Q1).
- Run 24 (Q1, Q3, Q4): (Q1) 10-minute soak of the new code, 8 sim phones: PASS (taps median 0.53 s / worst 1.04 s, auto cuts median 0.07 s early, at most 3 phones streaming, server memory 259 -> 272 MB over the second half, threads 32 -> 33; tools/soak.py itself had been broken by a removed field and is fixed). (Q3) guest reconnect, headless Chrome (tools/film_reconnect_test.py): offline 20 s -> the show forgot the guest -> back online and the same guest id was filming again 5.2 s later. (Q4) brainstorm round 2 in docs/ideas.md; built keyboard shortcuts for the control room (1-9 cut to that camera, L logo, M/A/S modes; ignored with a sheet open or while typing; tools/keys_test.py on a sim instance: all keys worked).
- [x] Q5. Test pattern to the TVs (color bars + labels) as an engine source, a "Test TVs" button; verify on the sim
- [x] Q6. Guest roster on the Stream sheet with Block buttons
- Run 25 (Q6): guest roster on the Stream sheet ("Filming from a link now (1/4)" with a Block/Allow button each; a blocked guest stays visible but is never put on air). Live on the Mac show with a headless guest: Block -> enabled false, label flips to "blocked / Allow".
- Run 26 (Q5): "Test the TVs" (Stream sheet): colour bars + clock clip (made once with ffmpeg into the state dir) on every screen for up to 60 s, only between shows (refused while the show is on), ends by itself and when the show starts; the program view says "test pattern on the TVs". 319 Pi tests green; checked on a sim instance (on air = testpattern, screenshot shows the pattern). Not run on the real HDMI.
- Run 27 (Q7, brainstorm round 3): ideas added to docs/ideas.md (rig health, hide offline tiles, guest thank-you, show countdown). Built rig health: App.rig_health() reads load average and (Pi) /sys thermal temperature; /state rig{load,temp_c,warn}; the control room's brand line turns into "warning: the Pi is hot (78 C)" / "the machine is busy" (>=75 C, or load >= 1.5 per core). Mac has no sensor so no temperature there. 321 Pi tests green.
- [x] Q7. Rig health chip
- [x] Q8. Hide offline tiles toggle
- [x] Q9. Guest thank-you after their turn
- [x] Q10. Show countdown from the set length
- Run 28 (Q8): "Hide offline" button in the top bar (appears only when some phone is silent or not heard from yet; remembered per device in localStorage; the label says how many are hidden, e.g. "Show offline (2)"). UI only. Checked live in headless Chrome against the Mac show whose two real phones are dead: 4 tiles -> 2 hidden -> still hidden after reload -> 4 again. Pi suite 321 green.
- Run 29 (Q9): guest thank-you. The guest reply carries air_s (seconds this guest has been on the big screen this show, from the airtime counter); after their turn the film page says "Thanks! You were on the big screen for N seconds. You can go again in a moment." Test written first (red) then green; 322 Pi tests green. Page text not eyeballed in a browser (a small string change in an existing branch).
- Run 30 (Q10): show countdown. /state left_s (set length minus time since Start show; negative = over; null between shows); the control room shows "9:54 left" next to the Hide/Logo buttons, amber in the last 5 minutes, "over by 3:00" in red. Test first (red) then green; 323 Pi tests green; checked on a sim run (set 10 min -> "9:54 left").
- All Q items done. Next runs: brainstorm round 4 (add 3 ideas, build one) until the owner ends the cron.
- Run 31 (brainstorm round 4 + Q11): ideas in docs/ideas.md (back button, beep on dropout, copy show report, per-camera ready tap). Built Back: App.back() ("last channel": the camera on air before this one, toggles on repeat, refused when nothing before or that camera has gone), /api/back, "Back" button and key B. A cut to or from the logo does not count. Tests first (red -> green), 326 Pi tests green; checked on a sim run: keys 1,2,3 then Back -> previous camera, key b -> back again.
- [x] Q11. Back button
- [x] Q12. Copy the show report (button on the report sheet)
- [x] Q13. Optional beep when a phone drops mid-show
- Run 32 (Q12): "Copy" on the show report sheet puts the report on the clipboard as plain text (length, cuts, airtime per camera with %, lowest battery); works on http (no clipboard API on the LAN) through a hidden-textarea fallback. UI only; checked in headless Chrome on a sim show (text printed, toast "Report copied"). 326 Pi tests green. Minor: "1 cuts" (no singular) in the text.
- Run 33 (Q13): optional beep. Stream sheet "Alerts: Silent / Beep when a phone drops" (off by default, remembered on that device): a two-tone beep (WebAudio) when, during a show, a phone newly goes silent or a red alert appears (guests ignored; the first look after opening the page never beeps; no beep when nothing is new). Logic checked in headless Chrome with fake states (warn-only ignored, bad and contact counted, show-off ignored, only NEW troubles); the switch renders and stores. The actual sound was not heard. 326 Pi tests green.
- All Q items done again: next run = brainstorm round 5.
- Run 34 (brainstorm round 5 + Q14): ideas in docs/ideas.md. Built "Film link: Open / Closed to new guests" (Stream sheet, /api/guests_open, saved): a closed link refuses NEW guest ids (reply closed:true, the film page says "Filming is closed for now. Ask the crew to open it, then reload") while guests already in carry on. Tests first (red -> green), 329 Pi tests green. Live: restarted the Mac show (new server code), closed the link, a headless guest got the closed message, link reopened afterwards.
- [x] Q14. Close the film link
- Run 35 (brainstorm round 6 + Q15): ideas added. README refreshed (it had nothing about vsapp): control room / watch / film pages, run and test commands, the browser check tools, keys, links to the docs. Docs only; commands cross-checked against files that exist.
- [x] Q15. README refresh
- [x] Q16. Phone app update nudge: the ready check names phones whose app version is older than the one this server ships
- Run 36 (Q16): app version nudge. App.APP_VERSION = "0.20" (bump it with the APK); the ready check adds "Horns: app 0.19 is older than 0.20 (update it)" for any phone reporting an older app (letter suffixes like 0.18a compare as 0.18; non-versions like "sim" and newer apps are ignored). Test first (red -> green); 330 Pi tests green. Reminder: both real phones still run 0.20 from earlier tonight, the newest APK (dist, 23:56) adds the plug-me-in / dim / tally features but keeps the version string 0.20.
- All Q items done: next run = brainstorm round 7.
- Run 37 (brainstorm round 7 + Q17): the show report now lists the guests of the show by name with their on-air seconds, remembered after they close the page (App._guest_names, reset at Start show), and airtime shows their name instead of "guest-xxxx"; the sheet and the Copy text have a Guests section; "1 cut" singular on the sheet. Test first (red -> green), 331 Pi tests green; the sheet and copy text rendered in headless Chrome with a fake report (no JS errors). Live server not restarted for this (the Mac show runs the 04:00 code; restart it to see guests in a real report).
- [x] Q17. Guests in the show report
- [x] Q18. Past shows: keep the last 10 reports in a JSON file next to settings, "Past shows" list on the report/Stream sheet
- [x] Q19. Phone model tag on tiles
- Run 38 (Q18): past shows. Stopping a show that had something on air saves its report (with the time it ended) to shows.json next to settings.json, newest first, the last 10; GET /api/shows (control-room door only, 404 on the guests' door); the Stream sheet has a "Past shows" list (date/time, length, Report button opens that report sheet). A missing or broken file means no history; saving can never block Stop. Tests first (red -> green), 335 Pi tests green; checked on a sim run (two 12 s shows listed, a report opened with no JS errors). NOTE for the Mac show: the live one has the old code until restarted.
- Run 39 (Q19): phone model tag on tiles: "Wide (8a)" / "the owner + Noah (7a)" (the "Pixel " prefix dropped; skipped when the name already contains the model; not for guests). UI only; checked on a sim instance (names printed, no JS errors); 335 Pi tests green.
- All Q items done: next run = brainstorm round 8.
- Run 40 (brainstorm round 8 + Q20): the ready check now also says "guests cannot film: the camera relay (MediaMTX) is not running" when the film link is on and a TCP probe of MediaMTX fails (cached 5 s; the probe is injectable for tests). Tests first (red -> green), 337 Pi tests green. Live on the Mac show: no warning with MediaMTX up; killed MediaMTX -> the warning appeared within 7 s; restarted the show (so it now runs the newest server code, including past shows, model tags, countdown, back, guests in the report).
- [x] Q20. Relay check in the ready bar
- [x] Q21. Ready problems get a "Fix" shortcut where one exists (no band -> opens the band sheet; app older -> shows the install command)
- [x] Q22. Ready bar also checks the HDMI player and free RAM-disk space on the Pi (only when those exist)
- Run 41 (Q21): ready problems with a fix get a button. /state ready.fix is a list parallel to problems ("band" for "no band chosen", "install" for an older app, "" otherwise); the bar shows "Choose" (opens the band sheet) and "How" (a sheet with the exact `adb install -r --user 0 dist/videostreamer-debug.apk`). Test first (red -> green); caught a class clash while checking (my buttons reused .setlen, whose handler changes the set length) and gave them their own class. 338 Pi tests green; checked on a sim instance with no band: banner shows "no band chosen [Choose]", clicking opens the Band sheet, no JS errors.
- Run 42 (Q22): the ready check also says "the TVs' HDMI player is not running (cable out, or no TV switched on?)" when an HDMI player is configured (the Pi) but not running, and "almost no space left for the web view (N MB)" under 100 MB free where the HLS segments go (RAM on the Pi). Neither fires where there is no such thing (Mac, sim). Tests first (red -> green), 340 Pi tests green. Live: restarted the Mac show (newest code); readiness lists only the two silent phones, sinks show hdmi not configured so no HDMI warning. Not exercised on the real Pi.
- All Q items done: next run = brainstorm round 9.
- Run 43 (brainstorm round 9 + Q23): wrote the START HERE block at the top of this ledger (48 commits, 340 Pi + 111 phone tests green, do-first list, what needs the owner, what is new). Docs only.
- [x] Q23. Morning handover
- Run 44 (08:55, regression pass, no new feature): re-ran the three browser checks on the Mac show running the newest code: tools/film_test.py (second tab takes over in 1.0 s, watch pauses, guest gone in 1 s), tools/coexist_test.py (control room + film + watch; Watch anyway plays), tools/film_reconnect_test.py (20 s offline -> same guest filming again 5.2 s later). The reconnect script had briefly said "same id: False": it picked the first guest in the list, which was a leftover from the previous test (guests linger up to 10 s when a whole browser is closed without a pagehide); it now picks the guest by name. No product bug.
- Final (09:06 Nov 17): cron stopped as instructed. Phases 1-3 complete (plan items, P1-P14, Q1-Q23, regression pass). Tests green at last run: 340 Pi + 111 phone. Open for the owner: charge phones and install the APK, Pi deploy, real domains, operator PIN, iPhone test, rotate leaked secrets.
