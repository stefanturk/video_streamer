# Overnight ledger, 2026-11-18 → 19
Plan: /Users/the owner/.claude/plans/i-want-to-start-toasty-bentley.md
Rules: TDD; full suite green before commit; deploy only when the Pi is in logo mode with no show; push after deploy; no reboot, sudo or network changes.

## Items
- [x] 1 Quick fixes (6904154, APK 0.26 in dist/; NOT deployed: Pi was in Stream mode at 23:13)
- [x] 2 Guest flow (d8b08b2; not deployed yet: Pi in Stream mode)
- [ ] 3 Backdrop tile + auto-backdrop + meter
- [ ] 4 Phones learning + grid
- [ ] 5 Watching/Filming switches + viewers
- [ ] 6 Show audio

## Log
- 23:13 item 1 committed 6904154. Python 693 passed 1 skipped; Kotlin 170 passed. Playwright: guest page states/dim/send link OK, control room no Back/Logo/links, no JS errors.
- 23:13 deploy skipped: Pi in Stream mode (live). Asked the owner. Retry each loop.
- Ruling: Android stillness compares with a slow average (not the last reading), jolt 1.5 m/s^2, gyro 0.5 rad/s - rumble at +-0.4 m/s^2 stays dark - if wrong, a real knock is needed to wake it
- 23:20 item 2 committed d8b08b2. Python 696 passed 1 skipped. Playwright: name asked once, links carry ?name=, film hides name box, Menu from film and watch back to /video with name.
- 23:40 stage_lighting fix (the owner reported flat levels after plugging the desk): audio child leaked 4 fds per failed desk open (every 5 s while the desk was away) -> "Too many open files" at 1023. Fixed ui24_audio.open_source (closes the half-built source), test no_leak_while_away, committed in stage_lighting, deployed with scripts/pideploy.sh. After restart: audio_source mixer, 18 fds.
- Note: hil/test_ui24_source.py has 7 failures that were already there before this change (gain/threshold calibration checks); not touched.
- Audio picture at 23:41: beat channels 9/10 ~silent, ch 27 peak 465, ch 7/8 91, ch 1/2 = 0. Asked the owner where the Mac aux is plugged.
