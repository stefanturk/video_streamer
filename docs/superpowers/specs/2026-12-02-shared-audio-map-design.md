# Shared audio map (group 3): review and step 1

the owner, 2026-12-02: label the desk's channels once (Mixes 1-10, Inputs 11-32, Drums inside Inputs), set it in EITHER app
(video_streamer or stage_lighting), shared when both run, each app fine alone. UI later: three expandable groups, tap a channel to
move it, device + channel picker like Ableton.

## Review before building (is this the right thing?)

Yes. Today the same facts live in several places that can disagree:

| Fact | stage_lighting | video_streamer |
|---|---|---|
| Stream channels | `settings.json ui24.video_tap_channels` (default [7,8]), editable | `setnames.MIX_USB`, `deskmux.MIX` = (7,8), hard-coded |
| Beat (kick/snare) | `ui24.beat_channels` (code default [25,26]; 9+10 on the owner's Pi), editable, also saved in Rooms | reads the lights' meter only |
| Inputs range | `ui24.video_tap_multitrack` (which channels are sent for recording) | `setnames.FIRST/LAST_INPUT_USB` 11-32, hard-coded |
| Names | none | settings `channel_names` (the owner's list) + `desk_names` read from the desk |

The gap that can bite: change the stream channels in the lights and the video app still files 7+8 as the show mix and puts
7+8 in usb.mp4. A shared map closes that.

Findings that shape the next steps:
- The lights already have a working kick/snare and mic-channel picker that applies live, and Rooms save it. The map must not
  become a competing second setting: when the lights are wired (step 2), their picker writes the map's `beat` role, and Rooms keep
  saving/loading it through the same path.
- The lights own the sound card on both the Pi and the Mac; video only listens on localhost (VST1 stream, VST2 multitrack,
  `/state` levels). So the lights' app is the natural writer; video edits go through it, and video alone writes the file itself.
- Both Pi services run as user `stefan`, so `~/.config/steezy/audio_map.json` is the same file for both.
- Hands off: showaudio, AudioMux, engine audio, the relay pump. Stereo shaping stays in the lights' sender.

## Step 1 (this commit): read-only module

`vsapp/audio_map.py`, byte-identical copy `stage_lighting/audio_map.py` (a test in each repo checks the other). Standard library.
`defaults()`, `validate(obj)`, `load(path)` -> (map, problems), lookups `group_of`, `is_drum`, `name_of`, `stream_channels`,
`beat_channels`. Nothing imports it yet: no behaviour changes in either app.

Rules: a channel is a mix or an input, not both; drums are inputs; stream = 1-2 mixes; beat = 1-2 mixes or inputs; channels 1-64.
A missing part takes today's value quietly; a broken part takes today's value and is reported in words; never raises, never
writes. Defaults: groups 1-10 / 11-32 / drums [20,25-30], the owner's names for 11-32, stream [7,8], beat [9,10] (his ruling:
25+26 is stale), device "" (the desk, found as today), rev 0.

## Next steps (each its own commit, TDD)

2. Writer + seeding: the lights' app writes the file (atomic, `rev` check: a save based on an old rev is refused). First run seeds
   it from the lights' current `ui24` settings, so nothing changes on the owner's Pi. Lights' picker and Rooms go through it.
   `deploy.sh` / `pideploy.sh` / the `/deploy` whitelist must ship `audio_map.py` from this step on.
3. Video reads it: show mix for filing and usb.mp4 (`MIX_USB`, `deskmux.MIX`), inputs range, names (instead of `channel_names`).
   Shows already recorded keep what their show.json says.
4. UI in both apps: three expandable groups, tap to move, device picker. Video's edits go to the lights' endpoint when it runs,
   else to the file directly.
5. Early-start photos + instrument labels ride on the names and drums.
