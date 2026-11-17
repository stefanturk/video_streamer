# Plan: webcam into the Pi, record streams on the Pi, delete + move files from the iPad

Written 2026-11-17 for the owner. Nothing here is built yet. Drone is out of scope.
Facts this plan rests on (read from the code today): phones record to MediaStore `DCIM/VideoStreamer/VS_*.mp4`
(`RecordingStore.kt` already lists and deletes them for `purge`); phones are received by one `ffmpeg -c copy` SRT listener each
(`vsswitch/run.py: srt_reader`), guests by `pull_reader` (RTSP from MediaMTX); the phone takes commands in its poll reply
(`Uplink.kt`); the Pi is a Pi 4 running vsapp as a systemd service.

## What can be tested without the Pi or the phones
- Mac: ffmpeg with the Mac's built-in camera (`-f avfoundation`) stands in for the USB webcam (same code path, different input args).
- Mac: recording tee, file API, delete guards, offload receiver, all with the sim, `fake_phone.py`, and real ffmpeg on local files.
- Kotlin: `./build_android.sh test` for the phone's list/delete/upload logic (pure functions + fake ContentResolver seams).
- NOT testable here (needs you, on the real hardware): v4l2 and the Pi 4 hardware encoder, mounting your drive, USB power, real
  upload speed, MediaStore delete on a real phone (phones are locked/dead), a real show's Wi-Fi load.

## Order (each step is shippable on its own; TDD, full suite, commit per step)

### 1. Webcam straight into the Pi  (your top want; small; Mac-testable)
- New source kind `usb` in the engine, beside `srt` and `pull`. A reader that runs one ffmpeg and outputs MPEG-TS like the others.
  - Pi: `ffmpeg -f v4l2 -input_format <h264|mjpeg> -video_size 1920x1080 -framerate 30 -i /dev/v4l/by-id/...-video-index0`.
  - If the camera offers native H.264 (Logitech C920/C922/Brio do): `-c:v copy`, nearly zero CPU.
  - Otherwise MJPEG in, `-c:v h264_v4l2m2m -b:v 6M -g 30` out (Pi 4 hardware encoder; `-g 30` = a keyframe every second so cuts are clean).
  - Mac (tests): `-f avfoundation -i "0"` with `-c:v libx264 -preset ultrafast -g 30`.
- Auto-detect: scan `/dev/v4l/by-id/*-video-index0` at start and every 10 s, so plugging it in makes a tile appear,
  unplugging makes it grey (same as a phone). `--webcam NAME=DEVICE` to pin one by hand.
- Tile photo: one frame every N s grabbed by a small second ffmpeg (or from the running stream), shown like a phone's snapshot.
- Control room: tile says "USB webcam" with a plug icon, no battery/Wi-Fi/tilt alerts (they do not apply). Ready check: "webcam plugged in but no picture".
- Pi 4 USB: webcam on a USB 2 port, the drive on a blue USB 3 port (they share less bandwidth). If the camera browns out, use a powered hub.
- Risk: some webcams ignore the 1 s keyframe interval when copying native H.264 -> cuts wait for the next keyframe. Fallback is the MJPEG route. Test on your cam.
- Tests: command-builder unit tests (every input mode); reader restarts when the device vanishes; tile appears/greys; Mac live check with the built-in camera.

### 2. Record the streams on the Pi
- One extra ffmpeg *output* on each existing reader, copy only, so no extra CPU:
  `-map 0:v:0 -c copy -f segment -segment_time 600 -segment_format mpegts -strftime 1 <rec_dir>/<cam>_%Y%m%d-%H%M%S.ts`.
  MPEG-TS on purpose: a power cut loses at most the current piece, and every piece plays by itself.
  Applies to **every input**: phones, guests (always, whether or not they are featured) and the webcam. The program mix (what the TVs show) is NOT recorded.
- Flags: `--rec-dir /media/vsrec/video` (off if not given).
- Safety, in this order:
  1. **Never write to the SD card by accident.** Record only if `rec_dir` is on a *mounted* drive (`os.path.ismount` of its mount point); drive missing = recording off, ready bar says so.
  2. Free-space floor (default 5 GB): below it recording stops and the ready bar goes red ("drive nearly full: free some space").
  3. Mount by UUID, `nofail`, read-write only the video partition. Software never touches the mixer partition.
  4. iPad switch "Record on Pi" (default on when a drive is mounted), shown in the ready bar with GB free and hours left at the current bitrate.
  5. "Safe eject": button stops recording, `sync`, unmounts (needs one sudoers line for `umount` on that path), then says "OK to unplug".
- Format: FAT32 caps a file at 4 GB (fine with 10-minute pieces); exFAT is fine on a Pi 4 kernel. ext4 is best but your mixer could not read it.
- Size: about 3.6 GB per camera-hour at 8 Mbps. Six cameras for five hours is about 110 GB. The 2 TB video partition is plenty.
- Mac (dev): the Docker listener path is not recorded; tests use native ffmpeg with file/pull sources.
- Tests: command builder; no `ismount` = no recording; space floor stops/starts; segment files appear and play (`ffprobe`); reconnect makes a new piece; switch and eject.

### 3. See, download and delete the Pi's recordings from the iPad (+ Mac pull)
- Pi routes, plain-http door only (never the guests' https door): `GET /api/rec` (files, sizes, durations, GB free),
  `GET /rec/<file>` (Range supported, so downloads resume), `POST /api/rec/delete`.
- Guards on delete: basename only (no `/`, `..`, symlinks), must be inside `rec_dir`, never a file still being written, never the program file in use.
  A file not yet marked "copied" needs a second confirm ("not on the Mac yet").
- iPad "Storage" sheet: Pi drive section (free space bar, files grouped by show/camera, sizes, delete, "free up copied files").
- Mac: `tools/pull_pi_recordings.sh` (curl `-C -` resume, remux `.ts` -> `.mp4` with `-c copy`, then `POST /api/rec/copied` with a size+SHA-256 check). Marks files "copied" so the iPad shows a tick.
- Tests: traversal/odd-name table (extend `test_abuse.py`), Range requests, delete guards, copied marks.

### 4. Delete phone recordings from the iPad
- Phone app (0.21): the status report carries `files` (newest 30: name, size, duration, pending, copied?) and the existing
  `free_gb`; new command `delete {name}` handled by `RecordingStore.deleteOne(name, current)`.
  Guards in the phone: name starts `VS_`, in `DCIM/VideoStreamer`, not pending, size > 0, duration > 0, not the file being recorded. Refuse otherwise and report why.
- Server: `registry.clean_report` sanitizes `files` (cap 30, name length, types); `/api/delete` queues the command (name checked against the last reported list); "copied" ticks come from step 5.
- iPad: the phone tile's battery/storage line opens that phone's Storage sheet: biggest first, one tap to delete, confirm showing size and "copied to Mac: yes/no". A low-space warning on the tile ("2.1 GB free: delete big files") links straight there.
- Tests: Kotlin guard table (current, pending, wrong prefix, wrong folder); Python clean_report, route, queue; sim phone honours `delete`.
- Needs you: install the new APK on each phone once.

### 5. Move files from the phone to the Mac without touching the phone
- `tools/offload_receiver.py` (standard library, runs on the Mac; can also run on the Pi). It tells the Pi it exists (`POST /api/receiver` every 5 s: address, free space, a random token), so the iPad shows "Mac ready: 1.2 TB free". Plain-http door only.
- Files go to `~/Movies/video_streamer/<phone>/<name>`; written as `.part`, renamed only after the SHA-256 matches. Resumable (`HEAD` gives the offset, `PUT` with `Content-Range`).
- Phone (0.21): command `offload {name, url, token}` -> foreground upload (wake lock + high-performance Wi-Fi lock), SHA-256 of the file, resume, retry with backoff. The receiver reports `verified` to the Pi, and only then does the file count as copied.
- Rules the phone enforces: only finished files; not while this phone is streaming in a show (unless you override); stop under 20% battery unless charging; pause if hot; stop at once if the phone is told to stream or record.
- Rules the server enforces: one upload per phone at a time, at most two phones at once (Wi-Fi is shared), progress shown on the tile.
- Speed: realistic 30 to 60 MB/s on good 5 GHz, so about 5 minutes for 10 GB.
- Tests: receiver resume/mismatch/partial/wrong-token cases with a fake phone; phone chunking and resume in Kotlin; end to end with `fake_phone.py` against the receiver.
- Needs you: the Mac running the receiver and on the same Wi-Fi; a real-phone speed test.

### 6. One button: "Offload and free space" (this is the between-bands tool)
- iPad button (and the same on a small Mac page at `http://localhost:9300`, served by the receiver, which calls the Pi's API for you so you only touch the Mac).
- It does, per phone, in order: copy every finished file (step 5) -> wait for `verified` -> delete exactly those files (step 4). Pi recordings: pull, verify, then optionally delete the copied ones (step 3).
- Never deletes anything that is not verified, and never a file still recording. Shows a plain summary: "copied 14 files (62 GB), freed 62 GB on 7a, 8a".
- Tests: the full chain with the sim; a verify failure leaves the file in place; a phone that drops mid-way resumes.

### 7. Docs, deploy list, soak
- `docs/pi-deploy-*.md`: drive mounting by UUID, the `umount` sudoers line, `--rec-dir` and `--webcam` flags, a unit-file change, plus a USB check.
- Extend `pi_preflight.sh` (read-only): is a drive mounted, free space, `/dev/v4l/by-id`, kernel exFAT support, ffmpeg has `h264_v4l2m2m`.
- Soak: sim cameras plus recording for 30 minutes; check the pieces, the disk floor and CPU.

## the owner's answers (2026-11-17) and what they change
- Free space on phones: **always ask first**. Offload **only between bands** (refused while a phone streams in a show).
- Webcam: **record its audio, never stream it.** The Pi's TS recording gets an AAC audio track from the webcam's mic (a UVC mic shows up as an
  ALSA device, read by the same ffmpeg as a second input, with `aresample=async=1` so it stays in step). The switcher/TVs/guests still get video only
  (the tile reader maps `0:v:0`). Phones keep their own audio in their own 4K files; the Pi's phone recordings stay video-only unless you ask otherwise.
- **Time matching:** each piece is named with its wall-clock start (`webcam_20261117-214500.ts`), and the Pi's clock must be right for that to line
  up with the phones' files. **A Pi 4 has no battery clock**, so with no internet it can start from the time it was last shut down. Added to step 2:
  the iPad sends its time to the Pi at show start (`timedatectl set-time` through one sudoers line) and the ready bar warns if the Pi's clock differs
  from the iPad's by more than 2 s. A clap/beep at show start gives a belt-and-braces sync mark in every audio track.
- Pi drive: undecided (the Pi's current SSD could not be reached from here; see sizing below). The code only needs a mounted folder, so either works.

## Sizing the Pi drive (my numbers)
At the phones' 1080p stream (assume about 8 Mbps; I will read the real bitrate from a recording) one camera is about **3.6 GB per hour**.
| Show | Cameras | Space |
|---|---|---|
| 1 hour | 6 | about 22 GB |
| 5 hours | 6 | about 110 GB |
| a busy weekend (3 nights x 5 h) | 6 | about 330 GB |
Plus the program recording (one more camera's worth). So: **128 GB** holds any single night, **256 to 512 GB** holds a weekend before you offload.
The microSD card that boots the Pi should not be used for this (slow, wears out).

## Questions still open
1. Which webcam (native H.264 + built-in mic, like a Logitech C920, makes step 1 easy)?
2. What is the Pi's SSD today and how much is free? From the Pi: `lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINT,MODEL; df -h` (I could not reach it: "router not found on 192.168.68.x").
3. Is the video partition on your 2 TB drive exFAT or FAT32 (`diskutil list`)? Only matters if the drive moves between mixer and Pi.

## Honest risks
- Everything on the Pi 4 is unproven until you deploy: v4l2 device names, the hardware encoder, mounting, USB power.
- The phone work (steps 4 and 5) cannot be tried on a real phone until they are charged and unlocked; Kotlin tests cover the logic only.
- Uploading while streaming shares Wi-Fi with the live video, which is why the default is to refuse that.

---
# Revision 2 (2026-11-17, after the owner's next answers). This section wins over anything above it.

## Rulings
- **No program recording.** "Program mix" meant the cut the TVs show; dropped. Record **all inputs**, every guest too, even when not featured.
- **Phone storage is the pressure**, so the order below puts "get files off the phones and free room" before the Pi's own recording.
- **Bridge:** the Mac and phones may sit on HomeNet while the Pi is on travel router. Everything must work across it.
- **Public site** (steezysound.com/film and /watch) and the local host.local versions are in scope as a plan; the guests' files must reach the Pi even when live video cannot.

## Across the bridge (design rule: the side behind the router's NAT makes the connection)
Things behind the router (Pi at 192.168.8.x, phones on travel router Wi-Fi) can reach out to the Mac on 192.168.68.x. The Mac cannot reach in to the Pi directly
(today it goes through the router hop in `pissh.sh`). I could not test this tonight (Pi unreachable), so this is the plan, not a fact:
1. **Uploads are outbound to the Mac.** Phones and the Pi push to the Mac's receiver. This works from either side of the bridge with no router change.
2. **The Mac talks to the Pi through an SSH tunnel** (`ssh -L 19200:localhost:9200` over the same router hop the deploy tools use). `pull_all.sh` opens it, uses `http://localhost:19200`, and closes it. Fallback if you ever add a router port-forward or Tailscale: use the Pi's address directly (needs your OK; I will not touch the router).
3. No broadcast/mDNS discovery. Addresses are explicit: the Mac tells the Pi its IP; the Pi tells phones.
4. The receiver also works when everything is on one network (the normal case at home).

## Public site: steezysound.com/film and /watch, plus the local pages
What exists: `/film` and `/watch` work on the LAN (host.local, self-signed cert). Stages:
- **Stage 0, now:** local pages, any phone browser on the party Wi-Fi. Recording on the Pi works for guests exactly like phones (step R2).
- **Stage 1, names + real certificate** (design already in `docs/big-plans.md` section 1): DNS A records to the Pi's LAN address, Let's Encrypt DNS-01 from the Mac, SNI. Same Wi-Fi only; gives the padlock, no warnings. Needs you: the DNS account and the domain.
- **Stage 2, off the Wi-Fi (the hard one):**
  - **/watch** is feasible: HLS over plain HTTP goes through a Cloudflare Tunnel or similar, about 3 to 6 s behind; the venue's upload speed limits viewers (about 4 Mbps each, so cap viewers or use a CDN).
  - **/film live** is hard: WebRTC needs UDP and usually a TURN relay (cost, a server you run). Do not promise live video from the open internet.
  - **/film guaranteed files** is feasible and is the answer to "at least the files go to the Pi": **the browser records its own camera (MediaRecorder, 1080p, 5 to 10 s chunks) and uploads each chunk over HTTPS** to `/film/upload`, which writes them to the Pi's drive. No UDP, survives drop-outs, resumes, and the file is better than the live stream. Works on the LAN too. iPhone Safari records MP4 (14.1+); needs a real-device test.
  - Pi must be reachable from the internet for this: tunnel (outbound from the Pi, no router change) to `/film`, `/film/upload`, `/watch` only. The control room never gets a public name.
- **Upload security** (before anything is public): per-guest session token, show code, max chunk size, per-guest and total quota, disk-free floor, sanitized names, files stored as inert data and never served back as pages, rate limits, the existing guests-door allow-list extended by exactly these routes, and tests in `test_abuse.py`.
- **Guest notice (needed):** `/film` must say "this show is recorded" and ask for a tap before the camera starts. Required fairness for strangers; also protects you.

## Gaps I found in the plan (now added)
1. **Per-show folders + a manifest.** Everything lands in `Show-<date-time>/<camera>/...` with a `manifest.json` (camera, who, start wall-clock, length, gaps, source: phone-4K / Pi-1080 / guest-browser). Needed so movie_maker and you can match files later; also lists "Pi 1080p copy exists for this 4K file".
2. **Half-written phone files.** Phones can leave `.pending` files after a crash. The offload includes them, runs `ffprobe` after the copy, auto-repairs with the existing `repair_recording.py`, and a file counts as safe only if it plays. Never delete the phone's copy unless the Mac copy plays.
3. **The Mac's own limits:** check free space before accepting; `caffeinate` during transfers so the Mac does not sleep; refuse if it would fill the disk.
4. **Phones need power and an awake service:** the ready bar warns "7a will not upload: 12% and not charging". Phones on old APKs ignore the new commands; the tile says "needs the new app".
5. **Retention on the Pi drive:** never auto-delete; at the floor, offer "delete files already copied to the Mac" (asks first). Pieces are small enough to delete one by one.
6. **Gaps inside a recording:** a phone that drops and returns makes a new piece; the manifest records the gap, so a missing minute is visible, not a surprise.
7. **Pi load:** N copy-only ffmpegs + the webcam encode + HLS on a Pi 4. The 30-minute soak with recording on must show CPU and temperature before show day.
8. **Only copy risk:** once a phone's file is deleted, the Mac copy is the only one. The one command can add `--also-to /Volumes/Backup` (second destination) so it is never one disk.
9. **Pi wear:** the boot microSD is never a recording target; logs rotate.
10. **Show-over summary:** at the end of a show the iPad lists what is not yet saved anywhere ("7a: 40 GB only on the phone"), so freeing room is one glance.
11. **Clock** (above): iPad sets the Pi's time; wall-clock names; a beep sync mark.
12. **Webcam audio:** recorded only (see answers above); clocks of the mic and the camera drift slightly, so audio is resampled to stay in step.

## New order (room first)
1. **Webcam into the Pi** (video to the switcher, audio to the recording only). Mac-testable with the built-in camera.
2. **Phone file list + delete from the iPad** (new APK 0.21). Smallest step that frees room, and it starts the APK install you need anyway.
3. **Phone -> Mac offload + `pull_all.sh`** (outbound uploads, the tunnel to the Pi, verify, repair, per-show folders + manifest). One command on the Mac.
4. **Pi records every input** (webcam, phones, guests), clock sync, drive checks, safe eject.
5. **Pi files on the iPad + pulled by `pull_all.sh`** (browse, download, delete-after-copy-asks).
6. **"Offload and free space" one button** (iPad and Mac page), show-over summary.
7. **Guest browser recording + upload** with the recording notice (LAN first; this is also the public-site safety net).
8. **Public names, real certificate, tunnel for /watch and /film** (Stage 1 and 2): design and your decisions first; no public exposure until the security list is done.
9. Docs, preflight, soak.

Fastest relief for phone storage today, with no new code: plug a phone into the Mac and run `tools/pull_recordings.sh` (it pulls, repairs and checks every file). Delete afterwards from the phone or with the existing `purge` once you have checked the copies.

---
# Revision 3 (2026-11-17): hub model, browser uploads, guests' 4K. Wins over earlier text where it differs.

## The Pi is the hub, the Mac only collects
- Phones (app and browser) upload to the **Pi's drive**, not to the Mac. The Pi is always on, on the same network as the phones, so the bridge problem only touches the Mac, and nobody has to wait for the Mac.
- The Mac gets files by `tools/pull_all.sh` (a script, not an app; later a double-click `.command`) through the tunnel. It can run any time, with the phones long gone. The control room's Storage sheet shows what is on the Pi and what the Mac has copied.
- Direct phone -> Mac upload stays an option for when everything is on one network.
- Cost: files are copied twice (phone -> Pi -> Mac). Size the Pi drive for 4K: about 20 GB per camera-hour. 1 TB recommended if you want several shows before collecting.

## Two upload lanes (browser and app)
- **Lane A, requested by the iPad:** the server mints a one-time slot for one named file (name, size, SHA-256 known from the phone's report or the page's saved recording). Only that file, only that size, only once. Used for "send me the 4K of the set".
- **Lane B, offered by a guest ("send a video I already have", any resolution including 1080p):** goes to an **inbox** folder, never mixed with show files. Rules: show code, size cap, quota per guest and in total, disk floor, `ffprobe` must call it a video, name replaced by a server-made one, never served back to browsers, never executed. It appears on the iPad as "Ana sent 1 video (3.2 GB, 1080p)" and you approve or delete it.
- Nothing else is accepted. A guest cannot upload "anything".

## Browser recording of 4K while streaming 1080p (best effort, labelled as such)
- The page asks for 4K, reports what it got, falls back to 1080p by itself. Sends 1080p live (sender scaled down) and records the full-size track with MediaRecorder.
- **Chunks are written to the browser's own storage (OPFS/IndexedDB) as they are recorded**, so closing the tab, a crash or walking away loses at most the last piece.
- When the guest comes back and opens `/film` (or the "come back" link from the thank-you screen), the page finds the saved recording and **uploads it automatically**, with a clear "sending your video, keep this open" screen. The iPad can also request it while the page is open (guests already poll the server).
- Honest limits: a closed browser page cannot be woken by the iPad (no background work on iPhone Safari; web push needs the site added to the home screen). Browsers can clear saved data (Safari after about 7 days unused). So for browsers: **automatic when they return, not guaranteed if they never do.** For anything you must have, use the Android app.
- The page stays awake with the Wake Lock API (iOS 16.4+), warns about low battery, and stops recording below a floor like the app does.
- A browser doing a 4K encode plus a 1080p stream is heavier and hotter than the app; the iPad shows heat/battery where the browser allows it. That is why this is "best effort".

## Android app (the reliable route)
- The app keeps its files until told otherwise. New iPad switch **"Collect from phones when they return"**: when an app phone connects to host.local with no show running, the server requests its uncollected 4K files by itself (battery/heat rules apply). If a phone comes back days later, it just happens.
- The phone owner does nothing and does not need to stay anywhere.

## Making it foolproof and easy (guests get less control, the iPad more)
- `/film` shows two big buttons: **Film live** and **Send a video I already have**. Nothing else: no resolution, no camera settings, no codecs.
- The server decides quality (iPad setting: "live 1080p, save 4K when the phone can"), the page just reports what it can do.
- Every failure becomes one plain sentence and one next step ("Camera is busy: close other apps and tap Try again"); the page retries by itself (network, tab takeover, resume).
- After filming: a "Thanks, your video is safe on this phone; open this page again to send it" screen with a short code and QR to return.
- iPad Storage sheet: per person/phone, what is on the phone, on the Pi, on the Mac; big buttons **Collect**, **Collect all**, **Free space** (asks first). Request a file from a phone/browser = one tap; it shows "waiting for phone" if the page is closed.
- Show notice on `/film`: "this show is recorded" plus a tap before the camera starts (also for uploads).

## Order change
Steps 3 and 7 of Revision 2 become: **3. phones -> Pi hub (lanes A/B, request/collect) + `pull_all.sh` to the Mac**, **7. browser 4K recording with local save + auto-upload on return, and the "send a video I already have" lane**. Security tests for both lanes go in `test_abuse.py` before anything is exposed beyond the LAN.

---
# Revision 4 (2026-11-17): iPad-driven, Mac direct first, Pi as a small buffer. Wins over Revision 3 where it differs.

## Who runs what
- `pull_all.sh` still exists, but it is the manual/backup way. The normal way is the **Mac helper**: a small background program on the Mac (a login item/launchd job, no window) that
  connects *out* to the Pi's control API, says "Mac ready, N TB free, here is my address", and does what the iPad asks (receive uploads, pull files from the Pi, verify).
  The iPad is the only thing you touch. The iPad shows a "Mac: ready / asleep / not found" chip.
- Mac asleep or lid shut: the helper uses `caffeinate` while working; the chip says "asleep" and requests wait; files stay where they are.

## Destination rule (decided by the server, shown on the iPad)
1. Mac helper ready, reachable and with room -> **phone uploads straight to the Mac.** Pi not involved.
2. Else Pi buffer has room above its floor -> upload to the Pi, marked "on Pi, not on Mac yet".
3. Else say so plainly: "No room: connect the Mac or free the Pi." Nothing is deleted.
- Later, when the Mac is ready: **"Move Pi files to Mac"** (Mac pulls from the Pi, verifies, then asks before deleting the Pi copy).
- The Pi is a **buffer, not an archive**: quota (default 256 GB, editable), never auto-filled past its floor.
- Pi recordings of the live 1080p streams (small, about 3.6 GB per camera-hour) use the same drive and the same rule.

## Far-away Mac / over the internet
- Direct phone -> far Mac over the internet is a bad idea: the venue's upload speed (often 10 to 50 Mbps) makes 4K take hours, and it needs a public path into your Mac.
- Feasible and easy instead: **Tailscale** (free for personal use) on the Pi and the Mac (optionally the iPad). It makes the Mac and Pi reachable by private names from anywhere, solves the router-bridge problem for the Mac<->Pi side, and needs no router change. Phones on the party Wi-Fi still upload to whichever is on the LAN.
- A far-away Mac can then **pull the Pi's buffered files** later (slowly, over the venue's upload) or just wait until you are home. Needs you: installing Tailscale on the Pi (not done tonight; it changes the Pi).
- steezysound.com does the public pages (/film, /watch). It is not used as the Mac<->Pi route.

## The 2 TB drive
- A USB drive can only be plugged into one machine at a time. The mixer and the Pi **cannot** use it together, and moving it between them means a safe-eject each time and a mixer that must never see a half-written drive. Not recommended for shows.
- If you want to keep the 2 TB for the mixer only: buy a small dedicated drive for the Pi. With the Mac-first rule the Pi only buffers, so **256 to 500 GB** is plenty (about $30 to $60, a USB SSD). Nothing like 1 TB on the Pi.
- If you would rather use the 2 TB for video only and buy something else for the mixer's multitrack: also fine; the software does not care which drive it is, only that the folder is a mounted drive.
- What the Pi has today is still unknown (could not reach it). `lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINT,MODEL; df -h` on the Pi would tell us; the buffer could be a part of it.

---
# Revision 5 (2026-11-17): the owner's architecture answers
- **Tailscale: later.** Build for the LAN and the router hop now. All "how do I reach the Pi/Mac" lives in one place (`net` helper: one function returning the base URL), so Tailscale drops in later.
- **Guest uploads: requested files + anyone may send a video** (no approval inbox, no show-code requirement for offers beyond the existing film code if on). "Junk is fine as long as it fits":
  still enforced because they protect the show, not the content: size cap per file, per-guest and total quota, disk-free floor (never fill the Pi or the Mac), `ffprobe` says it is a video,
  server-made file names, stored in `guest-uploads/` (separate from show files), never served as a page and never executed. A guest's video shows on the iPad as "sent" with a delete button.
- **Browser 4K: saved in the browser (OPFS/IndexedDB), uploaded on return**, as in Revision 3.
- **Mac side: background helper**, with these properties written into the build: idle cost near zero, polls with back-off when the Pi is away, `caffeinate` only while a transfer runs,
  one token-protected port, a one-line stop/start (`tools/mac_helper.sh stop|start|status`), and a log file. Also handles the macOS Local Network permission prompt (known issue on this Mac).

---
# Revision 6 (2026-11-17): webcam dropped; Mac-only first; what the Pi stores; record-only-if-the-phone-is-not
## What the Pi stores today (read from the code)
- Video: **nothing on disk.** The only video it writes is the TVs' near-live program as short HLS pieces in `/run/video_lan/hls` (RAM, gone on reboot) for /watch. Phones' streams and guests' video are passed through (`ffmpeg -c copy`), shown or dropped, never saved.
- Small files: `settings.json`, `shows.json` (last 10 reports), `showlog.jsonl`, logos in `assets/`. Nothing big.
- So today the Pi's own storage does not matter; it starts to matter only when we add recording.

## Recording rule (the owner's decision)
- **App phone that is recording (it reports `recording: true`):** the Pi records nothing for it. Its 4K file on the phone is the master; we collect it later, straight to the Mac if the helper is ready, otherwise whenever.
- **App phone that is streaming but NOT recording** (recording stopped, failed, or off): the Pi records the stream as a safety copy (1080p, 10-minute `.ts` pieces).
- **Guests (browser): the Pi records every guest stream**, always, because a browser has no master file we can count on. Plus the guest's own browser 4K save later.
- Phones keep all their files until you free space (asks first). Webcam: dropped for now.
- Decision point per source is live: the registry already has `recording`; the recorder starts/stops the tee when it flips (with a few seconds of debounce so a blip does not make a gap). Gaps and "who was covered by what" go in the show manifest.
- Space on the Pi stays small: guests only (about 3.6 GB per guest-hour) plus the occasional phone safety copy.

## What can be built and tested from the Mac alone (nothing needs the Pi, a real phone, or you awake)
Everything except real-phone and Pi-hardware behaviour, using the sim, `fake_phone.py`, headless Chrome with a fake camera (like `film_test.py`), and Kotlin tests in Docker.
1. **Server core (Python):** destination rule (Mac / Pi / no room), the files list in phone reports (`clean_report`), `/api/collect` and `/api/delete` queues, copied/verified marks, per-show manifest, storage quotas and floors, the record-only-if-not-recording rule. TDD.
2. **Mac helper + receiver:** registers with the show server, receives resumable uploads (PUT + Content-Range), SHA-256 check, `.part` rename, `ffprobe` playable check, repair via the existing `repair_recording.py`, `caffeinate` while busy, free-space refusal, start/stop/status script. Tested end to end against `fake_phone.py` (which will learn to "upload" a file).
3. **Recording tee** (guests and not-recording phones) with the mount/space guards. Tested with real ffmpeg on the Mac, file sources, and the headless Chrome guest; segments checked with `ffprobe`.
4. **Control room UI:** Storage sheet, Mac chip, Collect / Collect all / Free space (asks first), request-from-guest, destination shown, progress. Tested with Playwright against the sim.
5. **Guest browser pieces** that Chrome on the Mac can prove: `/film` buttons, "send a video I already have" (any size under the cap), the upload lane with its limits, the "this show is recorded" tap, local save in OPFS plus auto-resume on reopen (headless Chrome supports OPFS). Safari/iPhone behaviour stays untested.
6. **Android app logic (Kotlin, Docker tests):** files in the report, `delete` and `offload` commands, guards, resumable upload, battery/heat/streaming rules, auto-collect when back on host.local. The APK can be built and kept in `dist/`; installing and speed tests wait for charged, unlocked phones.
7. **Security tests** for every new route in `test_abuse.py` before the door is opened to guests.

## Not possible from the Mac alone
Real upload speed over the bridge, MediaStore delete on a real phone, the Pi's mount/exFAT/USB behaviour, iPhone Safari, and anything on steezysound.com (needs your DNS).

## Order (Mac-first; replaces the earlier order)
1. Server core + manifest + destination rule (no UI yet).
2. Mac helper + receiver, tested with `fake_phone.py`.
3. Control room Storage sheet + Mac chip + Collect / Free space.
4. Android: files list, delete, offload, auto-collect (Kotlin tests; APK built, install later).
5. Recording tee for guests and not-recording phones (Mac-tested), with the space/mount guards.
6. Guest browser: upload lane, "send a video I already have", saved-in-browser 4K with auto-resume, recording notice.
7. Pi pieces (deploy list, preflight additions, soak) and, later, public names and Tailscale.

---
# Revision 7 (2026-11-17): guests' 4K must reach the Pi; Start/Stop show behaviour
## Guests do not own... you do not own their phones, so their files are the hard case
- **Guest 4K goes to the Pi, always** (the only door a guest's browser has; the Mac helper is never exposed to guests). The Pi buffers it, the Mac pulls it later.
- At **Stop show**, every open guest page switches to "The show is over: sending your video. Keep this page open" and uploads the saved 4K automatically (rate-limited so it does not choke the Wi-Fi for the app phones' uploads).
- If the page is closed or the phone leaves first, three fallbacks, in order: (1) the **1080p stream copy the Pi recorded the whole time** (guests are always recorded), (2) the page uploads automatically the next time that phone opens `/film` (saved in the browser), (3) a "come back" link/QR on the thank-you screen.
- The iPad lists each guest as "4K: on phone only / on Pi / on Mac" and "1080p copy: on Pi", so you see exactly who still owes you what.
- Space: a guest-hour of 4K is about 20 GB. Until we know what the Pi has free, the Pi buffer has a quota and a floor and the guest page says "keep this page open; nothing is lost" when it is full. **A dedicated 500 GB USB SSD (about $40 to $60) makes this a no-brainer; plan for it, but do not require it.**

## Start and Stop show (read from `vsapp/app.py`)
- **Start show** (`start_show`): the show flag turns on; every phone is told to start recording (the reply's `record` is true; app 0.17+ follows it) and the switcher streams the phones it needs. Guests stream while the show is on. Not every phone necessarily streams the whole time (the director asks for the ones it uses) — to be confirmed in code and with a test before the Pi-side recording rule relies on it.
- **Stop show** (`stop_show`): today it tells every phone to stop recording and, because `keep_recordings` defaults to True, keeps every file. It does not collect anything and never deletes unless "keep" was switched off.
- **New Stop show behaviour ("Show over"):**
  1. Phones stop recording and close their files (as now).
  2. The server starts **auto-collect** for everything that can move now: app phones upload straight to the Mac if the helper is ready (else they wait; the Pi is not used for app phones unless you pick it); guest uploads start.
  3. The iPad shows a **Show over checklist**: one row per source and per file, with where it is (phone / Pi / Mac), its state (copied and verified, copying 40 percent, waiting, blocked) and, for every row not yet safe, a plain reason and one next step ("7a: 18 GB not copied, battery 6 percent: charge it, then tap Collect"; "Ana's 4K: page closed, 1080p copy is safe on the Pi: ask her to reopen the link"; "Mac not found: open the Mac helper or move the files to the Pi").
  4. The checklist stays until every recorded file has a verified copy off the phone (or you dismiss it). It is built from what each phone **reported recording** (files list + show time window), so a file that should exist but is missing from the phone's list is flagged, not silently absent.
  5. Deleting stays a separate step that always asks first.

---
# Revision 8 (2026-11-17): after the Opus review and the owner's answers. THIS IS THE CURRENT PLAN; where it differs from anything above, this wins.

## the owner's rulings
- **No file splitting.** A band = a show. Stop show closes every phone's file; that is the "between bands" moment and when collecting starts. (Phone files are one per show.)
- **Operator PIN on destructive actions** (delete, purge, free space, collect-and-delete, keep-off). Typed once on the iPad and remembered in a cookie. Viewing and normal show controls stay open. Never accepted from the guests' door.
- **Foolproof recording policy (the server decides, nobody picks):**
  - An app phone records its 4K whenever it has room (free space for the set length plus a margin) and battery above the floor. If it cannot, it says why and stays **stream-only**; the iPad shows "7a: streaming only (low space)".
  - A phone or guest that is streaming but not recording is **streamed to the Pi continuously**, selected or not, and the Pi records it whole (so a stream-only guest is never lost).
  - **Pi records everything it receives**, tagged by source in the manifest (no flip races). "Delete Pi copies whose 4K is verified" is a separate, asks-first action.
  - Guests' browsers: record 4K locally when the browser reports enough storage and battery; otherwise stream-only. Guests are never asked to choose. Their 1080p stream is always recorded on the Pi.

## Accepted from the review (blockers and risks, with the fix)
1. **Direction of the Mac helper.** The Pi cannot be reached from the Mac across the bridge, so the helper never initiates. The Pi polls `GET http://<mac>:9300/status` (address `mac_url` in settings, entered once on the iPad, printed by the helper on start). Phones PUT to the helper; the Pi pushes its own files to it. Every connection goes toward the Mac.
2. **Streaming set:** only the director's chosen phone streams today. New rule: a phone reporting `recording:false` during a show joins the streaming set (cost about 6 Mbps and heat each).
3. **Recording tee in Python, not a second ffmpeg output.** Raw TS bytes go from the read loop to a bounded per-source recorder thread; overflow drops and logs a gap; one append file per source per show; works with Docker or native ffmpeg; a failing disk never stops the live feed.
4. **Commands as state.** `collect:[{id,name,size,url,token}]` rides every poll reply as wanted state (like `record`); the report carries `uploads:[{name,offset,state}]`. `delete` stays a one-shot with string fields (new parser fields in `UplinkProtocol.kt` and `App.command`).
5. **Pending files:** the app marks its own orphaned `IS_PENDING` rows (not the current recording) finished at start and flags them "unfinished, repair on Mac", so Android's pending expiry cannot eat them.
6. **Realistic speed:** budget 5 to 15 MB/s through the router bridge; a 20 GB show file is then 20 to 70 minutes. The iPad shows ETA and never promises faster.
7. **Uploads need a streaming handler:** fixed chunks (16 to 64 MB per PUT with `?offset=N`) straight to disk, at most 2 uploads at once, allow-list extended only by that route; refuse uploads to the Pi while a show is on.
8. **MediaStore ownership:** keep the debug keystore stable, always `adb install -r --user 0`, add READ_MEDIA_VIDEO as a fallback; delete by `_ID` and re-check name+size.
9. **Delete safety:** the phone deletes only files whose SHA-256 a receiver confirmed (it stores those hashes itself); anything else needs `force` plus a double confirm and the PIN. Remove the `keep_recordings=false` auto-purge on Stop show and gate the existing `/api/purge` behind the PIN.
10. **Spoofed reports:** per-file, single-use tokens; the helper accepts only uploads the Pi announced (id, name, size, sha); guests' reports never carry `files` (dropped in `clean_report`).
11. **Name collisions:** key everything by (phone id, MediaStore `_ID`, name, size); the Mac stores `<phone>/<name>`, never overwrites, skips identical hashes, suffixes otherwise. Guard against MediaStore's "(1)" renames.
12. **Races:** one writer lock per upload id; truncate `.part` to the stated offset and fsync before reporting it; only finished files upload; delete locks the file.
13. **Disk fill:** Mac free space minus in-flight reservations; Pi records only to a mounted drive (never RAM or SD); guest quotas per IP plus a global cap (guest ids are self-made, so per-id quotas are not enough).
14. **Guest origin:** one canonical `/film` address in the QR and the come-back link (OPFS is per origin); `navigator.storage.persist()`; OPFS writes in a worker with an IndexedDB fallback; Safari support still to be proven on a real iPhone.
15. **ffprobe on guest files:** timeout, low priority, after upload, never served back.
16. **Corner cases to design in:** phone dies mid-upload (persist upload state, resume across restarts); Mac address changes or lid shut ("phone keeps the file", re-enter address); old APK ("needs 0.21", old servers send no state so the new app does nothing); app closed (collect happens when the app is next running; the tile says so); a file reported as recording whose finalize failed (ffprobe on the Mac before it counts as copied); wrong Pi clock.

## Build list for the day (Mac only, TDD, commit after each; never deploys to the Pi)
1. **Close the delete holes + PIN:** no auto-purge on Stop show, `/api/purge` and `/api/keep false` behind the PIN, PIN cookie on the iPad. (app.py, server.py, ui/index.html, test_app/test_abuse)
2. **Phone `files` + `uploads` in reports:** capped, typed, dropped for guests. (registry.py, test_registry)
3. **Collect as state + delete one-shot:** `/api/collect`, `/api/delete` (PIN, checked against the last report), one phone at a time, at most two overall, refused while the phone streams in a show. (app.py, server.py, tests)
4. **Mac helper:** `tools/mac_helper.py` + start/stop/status script; per-file tokens, PUT with offset, HEAD, writer lock, `.part`, fsync, SHA-256, ffprobe, repair, reservations and floor, never overwrite; the Pi polls `mac_url`. End to end with `fake_phone.py --upload FILE`, a kill-and-resume, disk-full and bad-hash cases.
5. **Android 0.21:** parser fields, resumable uploader with persisted state and hash cache, battery/heat/stream rules, `deleteOne` by `_ID` with the guard table (verified-hash only unless forced), un-pend orphans. Kotlin tests in Docker; APK built into `dist/`, not installed.
6. **Control room Storage sheet:** Mac chip, per-phone files, Collect, Free space (asks, PIN), the **Show over checklist** from Revision 7, ETA. Playwright against the sim.
7. **Python recording tee** for everything the Pi receives, with the mount/floor guards, the "not-recording phones join the streaming set" rule and the manifest.
8. **Foolproof recording policy** (space/battery check on the phone and the iPad's "streaming only: why" text).
9. If time remains: the guest "send a video I already have" lane on the LAN with caps and `test_abuse.py` cases, then guest browser 4K save + auto-resume. **Deferred:** Pi buffering of phone 4K, Tailscale, public names, webcam.

## Goal
By the end of the day, from the iPad alone, Stop show leads to Collect and every finished 4K file moves from each phone straight to the Mac, resumably and SHA-256-verified, into per-phone folders, with a plain checklist of anything not yet safe. Nothing is deleted from a phone unless the Mac verified it (or you forced it with the PIN and a double confirm). No path, old or new, lets a device on the party Wi-Fi, a spoofed phone or a lost reply delete an unverified recording. Everything connects toward the Mac so it works across the router bridge. Guests and stream-only phones are always recorded whole on the Pi.

## Definition of done
- Steps 1 to 8 committed with TDD; full Python and Kotlin suites green; soak still passes.
- One end-to-end run on the Mac: `mac_show.sh` + `fake_phone.py --upload` + the helper, killed mid-transfer and resumed, ending in a verified file and an allowed delete; disk-full and bad-hash cases refused.
- APK 0.21 built in `dist/`, not installed.
- Ledger entry listing exactly what still needs real phones or the Pi, plus your to-do list (charge phones, install APK, Pi drive, deploy).

---
# Revision 9 (2026-11-17): UI and UX decisions
- **Mac address:** the helper detects its own LAN addresses and shows them in big type on `http://localhost:9300` (and prints them). If the Mac can reach the Pi (same network) it announces itself to the Pi automatically; across the bridge you type it once into the iPad's "Connect Mac" box. The Mac chip turns grey with "re-enter address" when it stops answering. A `.local` name is offered as an alternative when both are on one subnet.
- **Files menu:** a **Files** button in the top bar opens the Storage sheet (everything: each phone, each guest, the Pi, the Mac, free-space bars, files, Collect all, Free space). Tapping a phone tile's storage line opens that phone's files directly. Same dark, rounded look as the rest of the control room; checked with Playwright screenshots, not by guesswork.
- **Show over:** tapping Stop show pops up the **Show over checklist** immediately (progress, blocked items with a reason and one next step). Closing it leaves a small badge on Files showing how many files are still not safe.
- **PIN:** asked once on this iPad (set on the first destructive action: choose a PIN, stored hashed, change needs the old one, forgot = clear one line in settings.json), remembered in a cookie until "Lock"; every delete still shows "Are you sure?" with size and where the other copy is.
- **No Mac at show end:** app phones keep their 4K on the phone; the checklist says "waiting for Mac" until it is ready (no 4K buffering on the Pi).
- **Duplicates:** the Pi and the Mac helper keep a SHA-256 index of everything stored. A repeat upload (a retry, a second tap, a guest re-sending) is answered "already have it"; the page/phone marks it done without sending the data again; a same-name different-hash file is kept with a suffix, never overwritten.
