# The "machine is busy" warning: proposal (2026-11-29, nothing changed yet)

## Today
`App.rig_health` (vsapp/app.py) warns "the machine is busy (load X on N cores)" when the one-minute load average per core is >= 1.5
(`RIG_BUSY`; load 6 on the Pi's 4 cores). the owner: it shows up when he notices problems, but it is not reliable.

## Why load is a weak signal (evidence from earlier today, 2026-11-29, on the Pi)
- Load average counts every process waiting for CPU AND every one stuck in disk/USB I/O wait. The 2 TB drive, the camera and the mixer
  all sit on USB, so a busy drive raises "load" with the CPUs idle.
- One-minute average: slow to rise and slow to fall, so the chip comes after the glitch and stays after it is over.
- With mpv (HDMI 4K) running: load ~9 and glitches; HDMI off: load ~3-4. Both sides of 6, but the glitches did not follow the threshold:
  the show sound stalled for ~2 s every 5-10 s while the load was 3-4 (USB stalls on the lights' capture, not CPU).

## What already measures the real thing (vsapp/health.py samples these every second, 48 h history)
- per stage delay: `lag_in_s`, `lag_mux_s`, `lag_hls_s`, `lag_webrtc_s`, and queues `q_engine_s`, `q_mux_s`, ...
- CPU per job and `cpu_total` (percent of one core, 400 = all four), `throttled`, `temp_c`, `mem_avail_mb`
- relay: `buffered_ms`, `k_gaps`/`a_gaps`, `dry`, `trims` (/state sound)

## Proposal
Warn about the effect, not the load; each chip names what is wrong:
1. **"the picture is running late (mux 2.1 s)"**: any of `lag_mux_s`, `lag_hls_s`, `q_engine_s` above 1.5 s for 5 s running.
2. **"the Pi's CPU is maxed (97%)"**: `cpu_total` above 360 for 10 s (not load: iowait is not CPU), naming the top job from the per-job columns.
3. **"the sound feed is stalling"**: relay `dry` or `a_gaps` rising during the last 30 s while the lights' feed is on.
4. Keep the "hot" chip (75 C) and add "throttled" when `throttled` != 0x0.
Keep the load number visible in the health history only.
Test first with fake health samples (a HealthMonitor series fed to a new `rig_health`), then wire; thresholds are the owner's to tune.
Needs one decision from the owner: is a chip for (1) and (2) enough, or does he want (3) too?
