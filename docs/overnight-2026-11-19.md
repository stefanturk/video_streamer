# Overnight ledger, 2026-11-18 → 19
Plan: /Users/the owner/.claude/plans/i-want-to-start-toasty-bentley.md
Rules: TDD; full suite green before commit; deploy only when the Pi is in logo mode with no show; push after deploy; no reboot, sudo or network changes.

## Items
- [x] 1 Quick fixes (6904154, APK 0.26 in dist/; NOT deployed: Pi was in Stream mode at 23:13)
- [ ] 2 Guest flow
- [ ] 3 Backdrop tile + auto-backdrop + meter
- [ ] 4 Phones learning + grid
- [ ] 5 Watching/Filming switches + viewers
- [ ] 6 Show audio

## Log
- 23:13 item 1 committed 6904154. Python 693 passed 1 skipped; Kotlin 170 passed. Playwright: guest page states/dim/send link OK, control room no Back/Logo/links, no JS errors.
- 23:13 deploy skipped: Pi in Stream mode (live). Asked the owner. Retry each loop.
- Ruling: Android stillness compares with a slow average (not the last reading), jolt 1.5 m/s^2, gyro 0.5 rad/s - rumble at +-0.4 m/s^2 stays dark - if wrong, a real knock is needed to wake it
