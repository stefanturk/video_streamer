# Latency brief (2026-11-30), for an Opus session

Goal: lower the picture's delay behind real life on the TVs / control room (WebRTC) and /watch, without touching the lights.
the owner: "I've seen about half as much latency". No HDMI work needed. He would rather not do the clock-on-a-screen test unless we must.

## Done today (b8d09e1, installed)
Switcher rate lock: picture queued in front of the mux (q_mux_s) now holds ~0.2 s (was creeping to 1.7 s). Not the subject here.

## Finding: the mux's internal hold comes in 0.5 s steps and is different on every start
`lag_mux_s` (picture seconds held INSIDE the mux ffmpeg: frames_in - frames_out) per Pi power-on / app start, from the 48 h health history
(median per run): 0.6, 1.07, 1.07, 0.7, 1.07, 0.87, 1.57, 1.57, 1.6, 1.1, 0.57, 1.6, 0.63, 1.53, 1.07, 1.6, 0.6, 0.87, 0.8, 0.83, 1.03.
Clusters at ~0.6 / 1.1 / 1.6 = steps of 0.5 s = `-max_interleave_delta 500000` in `mux_cmd` (vsapp/engine.py). Same code, same phones: the
start-up alignment of picture and sound decides which step a run lands on. The lowest runs (~0.6 s) are "half the latency".
Today 15:4x run: median 1.45 (the 1.5 step).

## Ideas, in order of value
1. Why does a run land on 0.6 / 1.1 / 1.6? Likely the sound's first timestamp vs the picture's at mux start (the relay's `pump` starts when
   the mux starts; the picture's PTS starts wherever the switcher is). Make the start deterministic at the low step.
2. Cheap guard: if lag_mux_s settles above ~1.0 s after the 15 s start-up grace, restart the mux (it re-rolls). Check it does not cost the HLS/WebRTC
   sinks their sound track (see restart_outputs).
3. Lower `-max_interleave_delta` (try 100-200 ms) and `-muxpreload`/`-muxdelay`; test offline with a synthetic TS + real-time s16le pipe, measure
   output delay with ffprobe -show_packets.
4. Keyframe interval on the phones (cut lands ~0.5 s after the decision), SRT latency (120 ms), HLS segment 1 s (only matters for /watch fallback).
5. lock target: LEAD_TARGET_S 0.15 in vsswitch/core.py (small).

## Hands off
AudioMux internals, showaudio.py, engine.py audio belong to the manager (q_bytes work): talk to them first. No Pi restart, install or push without the owner.
Tools: ~/Desktop/Python/stage_lighting/scripts/pissh.sh '<cmd>'; Pi /state engine.{lead_s,stretch,rates}; /api/health (+ ?past=1).
