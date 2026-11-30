# Show sound when a streaming angle drops (study, 2026-11-29, Mac only)

## What was measured (offline, `tools/mux_gap_repro.py`, real `engine.mux_cmd` with a local ffmpeg)
The program picture only comes from the current angle. If it stops for a while (the angle drops; the switcher needs `dead_after` = 2 s,
then another angle's keyframe), the timestamps stay continuous (the switcher rebases) but the wall clock has a hole.

| picture gap | mux output stall | audio afterwards |
|---|---|---|
| 0 s | none | continuous |
| 1 s | 0.62 s | continuous, none lost |
| 2 s | 1.62 s | continuous |
| 3 s | 2.67 s | continuous, picture 3 s behind the sound afterwards |

So: the mux holds the sound back while the picture is missing (interleave wait), the whole program stops for about the gap length
minus 0.35 s, then bursts out. Listeners (WebRTC/HLS) hear a dropout; no audio is lost, it is late. After a gap the picture also
stays behind the sound by the gap length (lip sync).
Not yet shown on the Pi: that this is the blip the owner hears (check `/state` sound.mux frames_in/out and the sink lag during a drop).

## Fix ideas (nothing changed; AudioMux/engine audio code is the manager's)
1. While the current angle is dead, the switcher emits a held frame (or a black frame) at the normal rate so the picture never stops.
2. Or the mux feeds the sound to the sinks without waiting for the picture (audio-only keep-alive) when the picture is late > 0.3 s.
3. Rebase the picture to the wall clock after a hole, so the picture does not stay behind the sound.
Test first: extend `tools/mux_gap_repro.py` into a unit test with a fake clock, then fix.

## Corner cases to run on the rig (quiet moment, one at a time; note the sound on /watch and the iPad)
- Phone Wi-Fi off; app swipe-closed; app force-killed; phone screen sleeps (battery saver).
- Two phones drop at once; the featured (on-air) angle drops; the last remaining angle drops.
- USB camera unplugged while featured; a guest leaves while featured.
- Each: does the sound keep playing without a hole? How long until the picture is back? Is the picture in sync afterwards?
