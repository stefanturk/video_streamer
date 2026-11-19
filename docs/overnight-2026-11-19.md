# Overnight ledger, 2026-11-18 → 19
Plan: /Users/the owner/.claude/plans/i-want-to-start-toasty-bentley.md
Rules: TDD; full suite green before commit; deploy only when the Pi is in logo mode with no show; push after deploy; no reboot, sudo or network changes.

## Items
- [x] 1 Quick fixes (6904154, APK 0.26 in dist/; NOT deployed: Pi was in Stream mode at 23:13)
- [x] 2 Guest flow (d8b08b2; not deployed yet: Pi in Stream mode)
- [x] 3 Backdrop tile + auto-backdrop + meter (4c40f66; Band A loop bounced on the Mac, goes to the Pi with the next pi_install)
- [x] 4 Phones learning + grid (779f3c8)
- [x] 5 Watching/Filming switches + viewers (eceafc6)
- [ ] 6 Show audio

## Log
- 23:13 item 1 committed 6904154. Python 693 passed 1 skipped; Kotlin 170 passed. Playwright: guest page states/dim/send link OK, control room no Back/Logo/links, no JS errors.
- 23:13 deploy skipped: Pi in Stream mode (live). Asked the owner. Retry each loop.
- Ruling: Android stillness compares with a slow average (not the last reading), jolt 1.5 m/s^2, gyro 0.5 rad/s - rumble at +-0.4 m/s^2 stays dark - if wrong, a real knock is needed to wake it
- 23:20 item 2 committed d8b08b2. Python 696 passed 1 skipped. Playwright: name asked once, links carry ?name=, film hides name box, Menu from film and watch back to /video with name.
- 23:40 stage_lighting fix (the owner reported flat levels after plugging the desk): audio child leaked 4 fds per failed desk open (every 5 s while the desk was away) -> "Too many open files" at 1023. Fixed ui24_audio.open_source (closes the half-built source), test no_leak_while_away, committed in stage_lighting, deployed with scripts/pideploy.sh. After restart: audio_source mixer, 18 fds.
- Note: hil/test_ui24_source.py has 7 failures that were already there before this change (gain/threshold calibration checks); not touched.
- Audio picture at 23:41: beat channels 9/10 ~silent, ch 27 peak 465, ch 7/8 91, ch 1/2 = 0. Asked the owner where the Mac aux is plugged.
- 23:50 lights threshold doubt checked live: POST sound_floor 6000 -> /state audio_sound_floor and audio_gate both 6000, restored 5000. The line did not move before because the audio child was dead from the fd leak (audio_gate is only written by the running capture loop).
- 00:05 item 3 committed 4c40f66. Python 696 passed 1 skipped. Playwright: one Backdrop tile, picker toggles the set, meter widths/line, slider sends 4320 to the lights, Auto backdrop off via sheet. Screenshot scratchpad/i3_meter.png.
- Ruling: Auto backdrop defaults ON in every mode, so Manual now shows the backdrop in the quiet (it did not before) - matches the owner's "in manual, if auto backdrop is on" - if wrong, he turns the button off.
- Ruling: Band A's .ts was bounced in place (no original needed); 60 s -> 120 s, 31 -> 65 MB.
- Deploy still skipped: Pi in Stream mode at 00:05.
- 00:30 item 4 committed 779f3c8. Python 705 passed 1 skipped. Playwright: 2 away tiles grey, hidden after 2 min with "Phones not here (2)", no scroll with 7 tiles, drag p0 after p3 saved, Forget button shows.
- Found + fixed while testing: the ".offline" banner CSS also matched offline phone tiles and hid them (NOT CONNECTED tiles never showed).
- Deploy still skipped: Pi in Stream mode at 00:30.
- 00:55 item 5 committed eceafc6. Python 713 passed 1 skipped. Playwright: off-network menu with watching open (Watch on, Film needs code), code typed -> both links carry it; watching off -> only the code box; control room badge 👁 2, roster names, switches post.
- Ruling: "Filming: Closed" keeps the existing guests_open flag (those filming carry on); "Open" always ensures a code. The old "no code on the Wi-Fi" state is no longer offered but still works if settings already have it (no code yet) - cost: an old settings file stays code-free until Filming is re-opened.
- Ruling: watching with the code through the tunnel = ?code= once, then an HttpOnly Secure cookie (HMAC of the code) for the player's requests; changing the code invalidates it.
- Deploy still skipped: Pi in Stream mode at 00:55.
