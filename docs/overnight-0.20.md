# Overnight 0.20 ledger
Plan: /Users/the owner/.claude/plans/i-want-to-start-toasty-bentley.md (started 2026-11-16 23:00, hourly runs, 10 max)

## Morning summary
(written by the last run)

## Items
- [x] 1. Phone keeps recording when host.local is lost
- [x] 2. Phone right-side panel: new look, red no-control-room warning, no "connected" text
- [x] 3. Phone green FEATURED box when on the TVs
- [ ] 4. Control room: disconnected phone = blank tile + one clear message
- [ ] 5. Charging: full-in estimate, "charging but still draining" warning
- [ ] 6. Hold-to-zoom follows the finger
- [ ] 7. Guest closes page -> tile goes fast, no "didn't start"
- [ ] 8. join -> film (/join redirects)
- [ ] 9. One camera job per phone (newest film tab wins; watch blocked while filming)
- [ ] 9b. Security hardening (guest https serves only guest routes, limits, headers)
- [ ] 10. Robustness sweep, version 0.20, docs/big-plans.md (steezysound.com/film + /watch, security), morning summary

## Log
- Run 0 (23:10): item 3 server half done and pushed: poll/report reply now has on_air (+ cut wakes long-poll). Phone half (Kotlin parse, RigHub.onAir, green box) still to do. Cron changed to every 15 min; model switched Opus->Sonnet mid-run.
- Run 1 (23:1x): item 1 done. Removed the 2-min lostContact stop (RigState/RigService) and its tests; recordAction tests now pin "no reply for 10 min keeps recording". Swipe-away stop untouched. Kotlin tests green (./build_android.sh test, 11 classes). Live check folds into item 2 install. Note: gradlew does not exist; Kotlin tests run via ./build_android.sh test (Docker).
- Run 2 (23:15): items 2+3 done (phone half). phoneStatus drops the "host.local connected" lines; new controlRoomWarning() red card (NO CONTROL ROOM / LOST THE CONTROL ROOM, only when no contact); parseReply reads on_air -> RigHub.onAir -> green FEATURED box above LIVE (only while connected); rounded dark panel, pill zoom row, rounded Feature me. Kotlin tests green (UplinkProtocolTest 42). APK built and installed on 7a + 8a (--user 0); both running, no crash in logcat, both reporting to the Mac show. NOT visually verified: both phones are behind a secure lock screen (screencap shows keyguard/black) and I do not bypass it. Morning: unlock a phone and eyeball the panel (pull the Mac show to see the red card). Notes: 8a battery 15% (charging), 7a storage warns "full in ~46 min (18 GB)": existing recordings, nothing deleted by me. Gradle tests run via ./build_android.sh test.
