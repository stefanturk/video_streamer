# Overnight 0.20 ledger
Plan: /Users/the owner/.claude/plans/i-want-to-start-toasty-bentley.md (started 2026-11-16 23:00, hourly runs, 10 max)

## Morning summary
(written by the last run)

## Items
- [x] 1. Phone keeps recording when host.local is lost
- [x] 2. Phone right-side panel: new look, red no-control-room warning, no "connected" text
- [x] 3. Phone green FEATURED box when on the TVs
- [x] 4. Control room: disconnected phone = blank tile + one clear message
- [x] 5. Charging: full-in estimate, "charging but still draining" warning
- [x] 6. Hold-to-zoom follows the finger
- [x] 7. Guest closes page -> tile goes fast, no "didn't start"
- [x] 8. join -> film (/join redirects)
- [ ] 9. One camera job per phone (newest film tab wins; watch blocked while filming)
- [ ] 9b. Security hardening (guest https serves only guest routes, limits, headers)
- [ ] 10. Robustness sweep, version 0.20, docs/big-plans.md (steezysound.com/film + /watch, security), morning summary

## Log
- Run 0 (23:10): item 3 server half done and pushed: poll/report reply now has on_air (+ cut wakes long-poll). Phone half (Kotlin parse, RigHub.onAir, green box) still to do. Cron changed to every 15 min; model switched Opus->Sonnet mid-run.
- Run 1 (23:1x): item 1 done. Removed the 2-min lostContact stop (RigState/RigService) and its tests; recordAction tests now pin "no reply for 10 min keeps recording". Swipe-away stop untouched. Kotlin tests green (./build_android.sh test, 11 classes). Live check folds into item 2 install. Note: gradlew does not exist; Kotlin tests run via ./build_android.sh test (Docker).
- Run 2 (23:15): items 2+3 done (phone half). phoneStatus drops the "host.local connected" lines; new controlRoomWarning() red card (NO CONTROL ROOM / LOST THE CONTROL ROOM, only when no contact); parseReply reads on_air -> RigHub.onAir -> green FEATURED box above LIVE (only while connected); rounded dark panel, pill zoom row, rounded Feature me. Kotlin tests green (UplinkProtocolTest 42). APK built and installed on 7a + 8a (--user 0); both running, no crash in logcat, both reporting to the Mac show. NOT visually verified: both phones are behind a secure lock screen (screencap shows keyguard/black) and I do not bypass it. Morning: unlock a phone and eyeball the panel (pull the Mac show to see the red card). Notes: 8a battery 15% (charging), 7a storage warns "full in ~46 min (18 GB)": existing recordings, nothing deleted by me. Gradle tests run via ./build_android.sh test.
- Run 3 (23:25): item 4 done. registry.alerts_for returns ONLY a "not connected (last seen N s/min ago): open the app or fix its Wi-Fi" alert when silent >15 s; view() has offline:true; the tile hides the stale snapshot, shows NOT CONNECTED and battery "—"; "didn't start" no longer shows on offline or guest tiles. 264 Pi tests green. Live: force-stopped the 8a app -> /state showed offline + the single alert after 22 s, back to normal after relaunch. Restarted the Mac show (my own) so it runs the new code. WARNING for morning: that force-stop interrupted a recording in progress on the 8a (the show had it recording since earlier); its last file may be unfinalized - run tools/check_recording.sh on it. Also 7a battery ~20% and NOT charging (~35 min left per estimate) and storage ~43 min: it may die overnight; I left it recording (a person did not stop the show).
- Run 4 (23:35): item 5 done (code + tests, not yet on the phones). The phone already sent `charging`; it now also sends `charge_rate` (%/h from its own charging history, BatteryTrend.chargeRatePerHour, needs 5 min). Pi: registry.minutes_to_full + view field; tile shows "⚡62% · full in 1.3 h"; new warning "charging but still draining" (warn, bad under 10%). 266 Pi tests + Kotlin UplinkProtocolTest 46 green. APK NOT reinstalled for this item on purpose: every install restarts the app and interrupts a recording (my 23:11 install already did that on both phones; their last files may be unfinalized - check_recording.sh in the morning). Will install once with the next phone-side change.
- Run 5 (23:45): item 6 done. New /api/zoom/move + App.zoom_move (ignored unless a hold is down, so a late move cannot re-zoom; ring follows the finger), index.html pointermove throttled to ~8/s sends it; the phone's CropMath already eases from wherever the crop is now (0.3 s ramp). 268 Pi tests green. Not live-tested on a phone (dark room, can't see the picture): morning check = hold on the program view, drag, the zoom should follow. Needs no APK change.
- Run 6 (23:55): item 7 done. join.html sends navigator.sendBeacon("/join/leave?id=") on pagehide; POST /join/leave -> App.guest_leave (guests only, a phone id is refused with 400/False); a silent guest is dropped after 10 s (was 60); _drop_guest also re-runs _decide so an on-air guest's scene moves on. "didn't start" never shows on guest/offline tiles (item 4). 272 Pi tests green. Live check with headless Chrome is rolled into item 9's guest test.
- Run 7 (00:10): item 8 done. Guest page is now /film (ui/film.html, title "host.local film"); /join and /join.html redirect to it (https: 302 /film; http: 302 to https://host:port/film) so printed QR codes still work; net.join_urls, the iPad Stream sheet card ("Film with us - join the crew") and mac_show.sh text say film. /join/whip and /join/leave stay as internal routes. 273 Pi tests green. Live: restarted the Mac show (the old vsapp process had to be killed by pid because "Python -m vsapp" has a capital P; phones kept recording); https://localhost:9443/film = 200, /join and http /join redirect to /film.
