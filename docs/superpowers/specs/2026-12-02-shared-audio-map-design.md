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

2. DONE (stage_lighting parts/21c_audio_map.py): first start with no map makes it from the lights' ui24 settings (their code
   defaults 25+26 / 7+8 when settings name none), changing nothing; if those channels break the rules no map is made. After
   that a good map's stream and kick/snare win at start (saved into settings.json before the capture child starts). The Mic
   Light kick/snare picker and Rooms write their change into the map (kept names etc.). GET /audio_map shows the map, its
   problems and why it is not in use; POST /audio_map {map, rev} saves (409 on an old rev, 400 with reasons) and applies at
   once: kick/snare as before, a new stream pair rebuilds the desk feed (same path as a kick/snare change; a short gap in the
   show sound). A broken map is ignored, never overwritten, never stops the lights. Without audio_map.py the lights run as before.
   Deploy: pi_offline_deploy.sh and deploy.sh ship audio_map.py; with pideploy.sh send it in a SECOND run after the parts and
   hub (an older rig's /deploy refuses the name). Test note: about ten lights tests start the real app with the real home
   folder, so running them makes ~/.config/steezy/audio_map.json on the Mac (from the Mac's settings; harmless).
3. DONE (video reads it). At Record the set keeps `audio: {stream, inputs, names}` from the map (read fresh; a broken map is logged
   once and the usual channels are used). show.json's Full Show pair, which WAVs go in the multitrack vs "More channels", and the
   names where the desk gives none all come from the set's own copy, so a later map change never renames an older set. Sets from
   before the map have no copy and keep 7+8 / 11-32 / the owner's names (what they were recorded with). usb.mp4 (deskmux) uses the
   set's show mix. A one-channel show mix is side "M" in show.json: the Mac filer makes it both sides of the Full Show, deskmux puts
   it on both sides of usb.mp4. The multitrack's 50 dB check protects the map's show mix as found at start. Settings
   `channel_names` is no longer read (left in old files). My calls: the desk-input numbering for the desk's own names (USB 11 = input
   1, deskname.py, setnames.input_of) stays fixed, as that is how the desk's USB is wired, not a label; tools/repair_recording.py
   keeps 7+8 (a one-off repair tool).
4. DONE (video c2ee5aa, 75d62f1; lights 203d1de, 408d88e, 47241e4, a40c38c). the owner: a real card picker (option B); each
   card keeps its own labels; only cards plugged in now can be picked; the pick is the PREFERRED card (wins when several are
   plugged in; plugged in late, the lights switch to it within 15 s; until then the Ui24 desk, as today).
   - Map: optional `in_use` (the card the top level belongs to), `channels`, `cards` {name: labels}; card_name/same_card
     (ALSA's "(hw:N,0)" ignored, "" = a Ui24), fresh_labels (1-2 ch = mixes; more = 1+2 mixes, rest inputs; a Ui24 = the
     desk defaults), switch_card. The top level is unchanged, so step 3 reads the same.
   - Lights: parts/21d_sound_cards.py lists cards without opening them (/proc/asound on the Pi; a 4 s helper process on
     the Mac), chooses preferred > desk > no change, switches with ONE capture command (set_card: card + its kick/snare +
     stream = one rebuild), a 15 s watch, GET /audio_devices. POST /audio_map refuses a card not plugged in and keeps
     in_use/channels/cards from the file. Only kick/snare must fit a card (desk mic slots past a small card hear silence).
     The picked card is never taken for an aux dongle. A pick switches the desk input on.
   - Screen: one JS block (channels-ui) identical in both pages (tests check): three groups, tap a channel for its
     buttons (Move first, Drum, Stream L/R, Kick, Snare, Rename), each saves at once with the rev; 409 reloads and says
     so; a stream change asks first (video: only while live). Lights: Audio > Channels; their page's names follow the
     map. Video: Sound > Channels; through the lights when they answer, else the file (no card change there).
   My calls: tap shows buttons instead of moving at once (no accidental moves); the parent decides which card the
   child opens (the child only falls back as today), so /state was not changed; mixes 1-10 have no default names
   (old sets' fallback names stay exactly as recorded); a mono stream cannot be set from the screen (L/R only).
5. Early-start photos + instrument labels ride on the names and drums.
