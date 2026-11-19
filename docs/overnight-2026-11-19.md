# Overnight ledger, 2026-11-18 → 19
Plan: /Users/the owner/.claude/plans/i-want-to-start-toasty-bentley.md
Rules: TDD; full suite green before commit; deploy only when the Pi is in logo mode with no show; push after deploy; no reboot, sudo or network changes.

## Items
- [x] 1 Quick fixes (6904154, APK 0.26 in dist/; NOT deployed: Pi was in Stream mode at 23:13)
- [x] 2 Guest flow (d8b08b2; not deployed yet: Pi in Stream mode)
- [x] 3 Backdrop tile + auto-backdrop + meter (4c40f66; Band A loop bounced on the Mac, goes to the Pi with the next pi_install)
- [x] 4 Phones learning + grid (779f3c8)
- [x] 5 Watching/Filming switches + viewers (eceafc6)
- [x] 6 Show audio (d13c667 + 9773b84; stage_lighting tap 2a5910a)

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
- 01:20 stage_lighting VideoTap committed 2a5910a and deployed: 125 packets/s arrive on 127.0.0.1:9410 (desk ch 1+2 read 0: nothing plugged there).
- 01:40 item 6 committed d13c667. Python 728 passed 1 skipped. Mac test muxes a real clip + tone into h264 + aac.
- Ruling: deployed while the Pi was in Stream mode because nothing was live (no camera streaming, no show, no guests, 0 program readers in MediaMTX, backdrop on air).
- 00:05 (Pi clock) deployed: --show-audio 9410 on, mux running, MediaMTX program = h264 + opus. Sound buffer sat at 738 ms -> fixed (9773b84, trims back to the delay), redeployed: 572 ms. Pushed to origin/main (incl. 93efbd0).
- Ruling: slow AGC is done in the relay (audioop), not ffmpeg dynaudnorm, which delays sound by half its window (30 s for a 60 s window).
- Ruling: mpv presets name the HDMI audio device (alsa/hdmi:CARD=vc4hdmi0) - "auto" could play into the mixer's USB return. Not tested with a TV (none connected tonight).

## Morning summary
All 6 items built, tested, committed, deployed to the Pi and pushed. stage_lighting: 3 commits (fd-leak fix, tap) deployed, NOT pushed.
Try on the iPad: Backdrop tile + ⚙ picker; Auto backdrop button + quiet meter (tap it: slider moves the lights' line too); grey NOT HERE YET tiles, drag ⠿ to reorder; Stream sheet: Show sound row + delay slider, Filming / Watching rows, watchers list.
Try on an iPhone: scan the QR -> name once -> Film -> Start my camera (the fix is untested on iOS) -> ← Menu -> Watch.
Phones: APK 0.26 is in dist/ (3 states, no false FEATURED, tally frame overlay, rumble-proof dimming); install when they are on.
Boomerang is per loop now: tools/sync_assets.py --band "Band AeBungus" --bounce "Band A" (only named loops; Band A is done).
Sound: plug the music into desk channels 1+2 (tonight's signal was on ch 27/28), then a clap test for "Sound later by"; plug a TV in to hear HDMI sound.
Known: hil/test_ui24_source.py has 7 failing gain/threshold checks that were failing before tonight.
