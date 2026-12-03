Status: agreed with the owner 2026-11-25 (approach B, one Mac app). Builder check done; the owner's answers are in the rulings below. This file is the design; the plan is the same text.

# Sets named by band and venue, filed by the Mac; one Mac app (2026-11-25)

## Context
the owner's night: he runs a show with Stage Lighting and Video Streamer, comes home, plugs things in and turns on the Wi-Fi.
**In the morning every set is on the 2TB, in its band's folder, with names a person can read, ready to point movie_maker or
the Ableton loader at.** Nobody sorts an inbox or opens a second app.

Today:
- A set is called `20261124-214024`, and its files are `usb.ts`, `Ch11.wav` and `VS_20261124_212150.mp4`.
- The Mac flattens everything into `2TB Storage/video_streamer/inbox/Phones__pixel-7a__VS_….mp4`.
- movie_maker can't read `.ts`, and nothing knows which channel is the kick.
- Show Collector, a second Mac app made on 2026-11-24, repeats what the iPad's Files menu shows, and its delete rules
  contradict the owner's.

The design was agreed in conversation on 2026-11-25, with plan B and one Mac app. A builder check was done, and the owner's
answers are below. The spec file `docs/superpowers/specs/2026-11-25-sets-named-by-band-one-mac-app-design.md` (uncommitted)
is updated to match this plan as step 0.

## the owner's rulings (2026-11-25)
- **Approach B:**
  - The Pi keeps its time names inside, and writes `show.json` saying what every file is called.
  - The Mac files each checked file at its final name and place.
- **One Mac app: Video Streamer.app,** started **automatically at login** (this reverses "start by hand"). Show Collector is
  retired, and **nothing of it is brought over**: the owner dropped both "give a drive a copy" and the Mac drive copy.
- **Band and Where (venue)** are picked in **Files**, together with the logo/backdrop choice.
  - You can change them before a set, during it, or afterwards, for **any recent set**.
  - You can tick several sets and give them a band in one go. A night where 3 sets all say "Band AeBungus" takes one fix.
- **The nudge:** a quiet, non-blocking line when Record is pressed with the same band as the last set:
  "Still Band AeBungus? Change". Nothing else asks.
- **A band with no logo** (a new typed band) gets a **text logo of its name** in a good-looking font that's cheap to draw.
  - It's used both for the full-screen logo and the corner logo.
  - The usual switches still turn it off.
  - Bands with their own videos (Band A's loops) keep them.
- **Times:** always the Pacific wall clock (`America/Los_Angeles`, PST/PDT), set explicitly in the code. The Pi is already in this zone.
- **Desk channels:**
  - The Pi records USB 11–32 (the inputs) and 7–8 (the show mix that's streamed with the video).
  - USB 9–10 are the lights' beat detection; they're not recorded and nothing changes there.
  - Last night's set has `Ch07`/`Ch08`, which become the Full Show file.
- **Files from no set** (phone clips filmed while nothing recorded) are a corner case, handled simply: see part 3.
- **Pointing works with no fixing.** No automatic import into movie_maker or the Ableton loader.

## The set on the 2TB
```
2TB Storage/Band A Shows/2026-11-24 Venue A/              <Band> Shows / <date> <Where>
  2026-11-24 Venue A Video/   USB Camera.mp4  Front.mp4  Moto.mp4  (Front 2.mp4 for a second clip)
  2026-11-24 Venue A Audio/   11 KICK.wav … 32 ….wav  gaps.log
  2026-11-24 Venue A Full Show Audio Stream.wav            the stream pair (2026-12-03: was "Full Show (desk).wav"), one stereo 24-bit WAV
  show.json
```
**The set folder:**
- It's `<date> <Where>`, or `<date> <Band>` when no Where is given.
- The date is the Pacific date the set started. A set starting before 06:00 counts as the night before.
- A second set for the same band, date and venue gets ` 2`, then ` 3`.
- It sits in the band's parent folder, `<Band> Shows/`, which is made if it's missing.
  - A known band can name its folder in `assets/<band>/band.json`, `{"shows_folder": "Band A Shows"}`.
  - That file is added for Band AeBungus.

**Why this works for each app:**
- **movie_maker** (`fcpkit/project.py`):
  - `discover_show_folder` finds the videos subfolder, the ≥4 same-length WAVs and the top-level "full show" audio by their content.
  - `.ts` isn't a video type it reads, so it must become `.mp4`.
  - The show mix must not sit in the Audio folder.
  - `band_dir_of`/`known_band` take the band from `<Band> Shows`, and `venue_of` takes the venue from the rest of the name.
- **Ableton loader** (`ableton_loader/matching.py normalize`): it drops a leading channel number, so `15 KICK.wav` is matched by "kick".
- **Names are made safe for Finder:** no `/` or `:`, no leading dot, at most 80 characters.
- **Audio:** a channel the desk left unnamed keeps the desk's own name, and a rotated WAV (`Ch11-2.wav`) becomes `11 KICK 2.wav`.

## Work, in order (TDD each; one commit per step; tests: `python3 -m unittest discover -s vsapp/tests -t .` plus `tools/tests`, `mac/test_launcher.py`)

0. **Update the spec** to match this plan (venue, renaming, text logo, channels, no drive copy, auto start), and commit it.

1. **Pacific time and set names** (new `vsapp/setnames.py`, pure):
   - `pacific(t)`, using `zoneinfo("America/Los_Angeles")`, plus `set_folder(...)`, `night_date(t)`, `safe(name)`, `video_names(...)`, `channel_name(usb, desk_name)`.
   - Replace the `time.localtime` naming in `autosend.show_title` and the app's show cards with it.
     `show_start` keeps parsing the internal id (the time-named folders stay).

2. **The desk's channel names** (new `vsapp/deskname.py`):
   - Read the Ui24's `i.<n>.name` over its web socket (192.168.8.200; the Pi reaches the desk directly) at Record and at Stop.
   - Map USB 11–32 to inputs 1–22 (`docs/multitrack.md`), and keep the last good names in settings.
   - If the desk can't be reached, use the last names, else `Ch11`. The show card then says the names are missing.
   - Tests run against a fake socket.

3. **show.json** (`vsapp/app.py`, `vsapp/autosend.py`, `vsapp/sender.py`):
   - **Written into the set folder on PI RECORD** at Record, at Stop, and on every rename. It holds:
     - the set name, band, venue and `shows_folder`;
     - the internal id, and the start and stop times;
     - `files`: each file's path as it arrives on the Mac mapped to `to` (`Video/…`, `Audio/…`, or a top-level name), its `kind`, and `remux` for `.ts`.
   - **The phone files in it** are those assigned by time (`autosend.assign`) and the direct-to-Mac ones (`collector.copied_items`).
   - **Sending:** `send_show` sends `show.json` first. It is resent when it changes (the sent record already compares size and
     modification time), and never cleared from the Pi.
   - **"Other <day>" groups get one too:** `shows_folder: "Other recordings"`, set `<date> Other`, videos named
     `<camera> <HH.MM>.mp4`. They file and clear like any set.
   - Sets on PI RECORD from before this change get one at startup, named `Unnamed set` (they can be renamed in Files).

4. **The filer** (`tools/mac_helper.py`, or a new `tools/mac_filer.py` the helper imports):
   - **Moving a file:** after a file is verified, it moves to `<root>/<shows_folder>/<set>/<to>` once that set's `show.json`
     has arrived. Until then the file waits where it was received. On the same volume this is a rename.
   - **`.ts` to `.mp4`:** `ffmpeg -c copy -movflags +faststart`. It's kept only if the duration and frame count match
     (ffprobe), and the `.ts` is then removed. If it fails, the `.ts` is kept under its final name and the card says so.
   - **The Full Show:** once both Ch07 and Ch08 are verified, they're interleaved into one stereo 24-bit WAV, then the monos are removed.
   - **The done record follows the file:** the verified `HEAD` gives `X-Archive: 1` only once the file is at its final place and checked.
     This keeps the 2026-11-25 rule: Pi and phones clear once a file is safe on the Mac, on the 2TB or the Mac disk.
   - **Renames:**
     - A new `set` or `shows_folder` in `show.json` moves the folder.
     - The move is refused if the folder holds an app's work: `<set> Data`, `<set> Project`, `*.als` or `*.fcpbundle`.
       The Pi's show card then says "already opened in movie_maker/Ableton: rename it there".
     - A taken name gets ` 2`. Nothing is ever overwritten.
   - **Mac disk:** with the 2TB away, the filer uses the same layout in `~/Movies/VideoStreamer/`. When the 2TB comes back, each
     set is copied with Show Mover's checked copy (`show_mover` `move.py`, merged from the `show-mover` branch), and removed
     from the Mac disk once it's checked.
   - **Status:** `/status` reports filed sets and refusals, so the Pi can show them.

5. **Band and Where in Files** (`vsapp/app.py`, `vsapp/server.py`, `vsapp/ui/index.html`):
   - **The top of Files:**
     - "Next set" / "Now recording": a **Band** picker (known bands with logos, then bands typed before, then "New band…") and a **Where** box.
     - Where is remembered for the night and offers past venues.
     - The logo/backdrop choices move up here too. Picking a known band calls today's `set_band`.
   - **Each recent set's card** (`shows_view`, `showCardsHtml`) shows the band and venue with Rename.
     - Tick several cards, then "Set band…" / "Set where…", to fix several sets at once.
     - "Recent" means any set still on PI RECORD or filed in the last 30 days (my call).
   - **The nudge:** pressing Record with the same band as the last set (that night) shows "Still Band AeBungus? Change" for
     10 s, without blocking. My call: it doesn't show while the same band is recording back-to-back sets inside 15 minutes.
   - **API:** `POST /api/set/name {id|ids, band, where}` and `POST /api/next {band, where}`.
     The state gains `next_set` and `set_names`.

6. **Text logo for a band without one** (`vsapp/assets.py`, `vsapp/overlay.py`):
   - Typing a new band makes `assets/<band>/corner-logo.png` (transparent) and `assets/<band>/logos/<band>.ts` (a looping title card).
   - Both are made with ffmpeg `drawtext` (the Pi has it; no Pillow) and a bundled open-licence display font in `assets/fonts/`.
   - It runs once, at `nice 19`, in the background, never during a recording.
   - From then on the band behaves like any other: the Logo switch and backdrop choices work the same.
   - Bands with their own loops (Band A) are untouched.

7. **One Mac app at login** (`mac/launcher.py`, `make_app.sh`, `tools/mac_helper.sh`):
   - **`--background` mode:** the receiver plus the filer, no window, `caffeinate -i` while a transfer runs.
   - It's started as a login item that points at the app's own executable in /Applications. Running from the app bundle avoids
     the Desktop block, and macOS asks once for the 2TB (removable volume): click Allow, no Full Disk Access.
   - "Start at login" is on by default.
   - **The window** reuses the background receiver on port 9300 instead of starting a second one.
   - `mac_helper.sh install/uninstall` now point at the app. `start` stays for working from the repo.

8. **Retire Show Collector:**
   - Remove its tile from `steezy_studio/registry.json`, and update `steezy_studio/docs/plan-unified-storage.md` and the
     show-collector spec to say it was retired and why.
   - Archiving the GitHub repo is **asked first** at that step.

9. **Re-file last night's six test sets:** a one-time command reads `2TB Storage/video_streamer/inbox/`, which also undoes
   the flattened `Phones__x__y` names. The sets come out as `Unnamed set`, and they're renamed on the iPad afterwards.

## Reused, not rewritten
- **Pi side:**
  - `autosend.assign`/`pending_files`/`done_record`, `sender.send_show` (resume, SHA, `X-Archive`/`X-Boot`/`X-Label`);
  - `collect.Collector.copied_items`, `App.set_band`, `assets.sources`, `overlay.corner_logo_path`/`LogoStage`;
  - `shows_view`/`showCardsHtml`/`activityHtml`.
- **Mac side:** `mac_helper.Helper` (verify, done records, boot id), `mac/launcher.py` (helper start, Bonjour), Show Mover's
  checked copy.

## Verification
- **Unit tests** for every step. The fixtures include:
  - movie_maker's `discover_show_folder` and the Ableton loader's `normalize`, run against a filer-made set
    (videos found, multitrack ≥4, north star found, every WAV matched by name). This check is added to `tools/tests`; it reads
    the sibling repos when they're present.
- **Mac, end to end:** a fake set (`tools/storage_ui.py` style) goes Pi sender → helper → filer, and the 2TB layout above
  comes out exactly. Then a rename moves it, and a set with a `Project` folder refuses the move.
- **UI screenshots** (`tools/storage_ui.py`) of Files with the Band/Where pickers, ticked-cards rename and the nudge.
- **Live check, with the owner's OK to install:**
  - Before: `pi_install.sh --sd-storage --drives --multitrack`, then log in so the app starts by itself.
  - The night: set Where = Venue A and Band = Band AeBungus, and record two 30 s sets.
    - The second Record shows the nudge; pick a new band, "Test Band".
    - Its text logo appears.
  - At home: plug in, join the Wi-Fi, and touch nothing. By morning, without opening anything:
    - `Band A Shows/2026-11-24 Venue A/` and `Test Band Shows/2026-11-24 Venue A/` exist with readable names;
    - movie_maker and the Ableton loader open them with no fixing;
    - PI RECORD and the phones have cleared.

## Approaches considered

- A. The Pi records with final names: rejected (the copy engine keys on time-named folders; renaming open files is fragile).

- **B. The Pi keeps time names inside and writes show.json; the Mac files (chosen).** The copy engine stays untouched; names can be fixed after the show.

- C. Both: rejected (most work, only gain is a tidy PI RECORD).

- Mac side: Video Streamer.app only (chosen). Rejected: Show Collector as the front end (two windows, two sets of delete rules) and Video Streamer importing Show Collector (the dependency upside down).



## Non-goals

- Automatic import into movie_maker or the Ableton loader; a folder per night; phone app changes; giving drives a copy (dropped by the owner); copying drives plugged into the Mac (dropped).
