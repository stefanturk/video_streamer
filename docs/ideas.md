# Ideas for making this better for live shows (brainstorm, 2026-11-16 night)

Marked **built** (overnight), **next** (small, safe, worth doing), **needs you** (a decision or hardware), **later** (big).

## Before the show
- **Ready check** - one list that says "ready" or names the problems: every phone online, battery or charging, storage for the
  set, Wi-Fi strong, not hot, band chosen. Tonight's 7a/8a at 10% with no charger is exactly what it would have caught. **built (P8)**
- **Charge plan** - the tile already knows minutes left; a "will it last the set?" line using the set length you type in. **next**
- **Phone tray checklist** - a printable card: stand, lens clean, 4K on, charger in, Wi-Fi = travel router. **needs you**
- **Preflight from the Pi** - the read-only check (tools/pi_preflight.sh) runs from the iPad as a button. **later**

## During the show
- **Airtime per camera** - how long each angle was on the TVs, live on the tile ("on air 3:20"), so you can see who is
  being ignored. **built (P9)**
- **Panic / fallback** - one big button: logo now, and nothing changes until you tap a camera (the Logo tile does this; make
  it a dedicated thumb-sized button on the control room). **next**
- **Guest turn order** - when 3 guests all press Feature me, today they take turns by who pressed first; show their queue
  position on their page ("you're 2nd"). **built** (guest page: "You're in line: N cameras before yours", f661674)
- **Audio on the program** - the TVs show video with no mixer sound; the real fix is the stage_lighting mixer tap. **needs you** (OK needed)
- **Smart zoom** - the Smart mode picks the camera; it could also nudge a gentle crop onto the loudest performer. **later**
- **Tally light on the phone** - the phone's screen border goes red when it is on air (the FEATURED box is the first step). **built** (red frame round the screen while on air, MainActivity)

## After the show
- **Recording check** - after Stop show, the control room lists each phone's file with size and "plays: yes/no" (today
  tools/check_recording.sh does it by hand over adb). **later** (needs the phones to report their files)
- **Show report** - one page: length, airtime per camera, cuts, alerts, which phones ran low. The data is already in the show
  log. **next**
- **Guest clips** - keep each guest's on-air seconds on the Pi (MediaMTX can record the guest path). **needs you** (privacy: do
  guests agree to be recorded?)

- **Files sheet: one kind of percentage** - the phone's name row shows its battery % (e.g. "16%", "74%") right above the blue
  "Copying N%" chips, so it looks like copy progress that is stuck. Drop the battery from that header (it is on the tile) or label
  it with the bolt/"battery". the owner's note 2026-11-17: no need to show that number there. **built** (0.24h: battery icon, "Copying N%", "N GB" free; no bare number)

- **Files sheet: label every number** - the phone's name row shows its battery % (e.g. "16%", "74%") right above the blue
  "Copying N%" chips, so it reads like copy progress that is stuck. Keep the battery (the owner 2026-11-17) but always say what a
  metric is: "battery 16%" (with the bolt when charging), "copying 40%", "free 61 GB", never a bare number. **built** (0.24h: battery icon, "Copying N%", "N GB" free; no bare number)

- **Files sheet: make the battery % obviously a battery** - the phone's name row shows its battery % (e.g. "16%", "74%") right above
  the blue "Copying N%" chips, so it reads like stuck copy progress. Keep it (the owner 2026-11-17), but give it a battery icon (bolt
  when charging) or a "battery" label so nobody reads it as something else. **built** (0.24h: battery icon, "Copying N%", "N GB" free; no bare number)

- **Stop copying** and **auto-copy off cancels the running queue** - **built (0.24g)**.
- **Files sheet: phone battery shown as an icon** (fill level, bolt when charging, no bare number) - **built (0.24h)**.
- **iPad top bar: no "host.local / control room" text, no set length or countdown (Start/Stop show by hand), one row at iPad widths, phone-drop beep replaced by a red flashing tile (+ buzz where the browser can)** - **built (0.24i)**.
- **Copying: one phone at a time, lowest battery first (charging last, then least room left, then who asked first); the Files sheet shows MB/s and "about N min left" per phone** - **built (0.24j)**.
- **Phone app 0.22: the 0.5x lens button is back on the 7a/8a (their ultrawide stops at 0.53); the screen goes black when the phone sits still for 10 s and wakes on movement or touch (no button; stays lit while a warning or "plug me in" shows); hold-to-zoom starts moving at once and settles at the end (also on the guest page)** - **built (APK 0.22, not installed yet)**.
- **Phone app 0.23: Feature me greys out ("waiting for the show" / "not connected") when no show is on or the control room is out of reach; the guest page says "LOST THE SHOW ... check your signal, or join the party Wi-Fi if you're at the venue".** APK built, not installed. **done**
- **Guest page + Pi: a guest phone that is put down or pocketed now shows "not being held?" on the iPad (amber, not red "tipped over"; a phone steady on a tripod is not nagged); the guest page links "Send us your videos" on its first screen; the send page takes several videos at once, one after another, and files them in the folder of the current or last show (no show needed).** No APK change. **done**
- **iPad: each guest in the Stream sheet has an Unlimited button. An unlimited guest stays on the big screen until they let go or you cut away, and can go again at once; the guest page says so.** Per guest, off by default, forgotten when the guest leaves. No APK change. **done**
- **iPad: the Files sheet and Show over checklist say "N videos sent in by guests for this show" and which Pi folder they are in.** (The Pi never serves files back, so it is a line of text, not a clickable link.) **done**

## Safety and security
- **Operator PIN** for the control room (today anyone on the LAN can purge recordings). **needs you** (decision), see big-plans.md.
- **Show code for /film** - **built (P3)**.
- **Router/venue Wi-Fi isolation check** - a phone that can't reach host.local says why (client isolation, wrong network). **built** (APK 0.29, not installed: the red card says not on Wi-Fi / wrong Wi-Fi / Pi not answering; the name shows only if the OS allows it)

## Phone app
- **Screen dimming while recording** - the phones sit in the dark; a black "dim" screen saves battery and heat (the 8a
  overheated on a pad). **next**
- **Low-battery nudge** - at 20% the phone shows a big "plug me in". **built** ("PLUG ME IN" / "PLUG ME IN NOW", UplinkProtocol batteryNudge)
- **Landscape lock + stand tilt guide** - a level indicator while setting up. **later**

## Platform
- **Real domains** (steezysound.com/film and /watch) - docs/big-plans.md. **needs you**
- **iPhone/Safari guest test** - nobody has opened /film on an iPhone yet. **needs you** (an iPhone)
- **Pi deploy of 0.19c/0.20** - docs/pi-deploy-0.20.md. **needs you**

## Round 2 (added in phase 3)
- **Keyboard shortcuts** for a laptop-run show: 1-9 cut to that camera, L logo now, M/A/S manual/auto/smart; ignored while a sheet is open
  or you are typing. **built (Q4)**
- **Test pattern to the TVs** - colour bars + clock out of HDMI to check cabling and overscan before doors. **built (Q5)**
- **Guest roster** on the Stream sheet - who is in the show, a Block button each. **built (Q6)**
- **Auto-lower stream quality when a phone gets hot** (1080p -> 720p) instead of pausing the stream. **later**
- **Camera order** - drag tiles into the order the keys 1-9 use. **later**

## Round 3 (phase 3, 00:30)
- **Rig health chip** - the Pi (which also runs the lights) shows "hot" or "busy" under the brand before it drops frames. **built (Q7)**
- **Hide offline tiles** - a toggle that tucks away phones that are not connected. **built (Q8)**
- **Thank-you screen for guests** - after their turn the page shows how many seconds they were on the big screen. **built (Q9)**
- **Show countdown** - "12 min left" clock in the top bar, amber at 5 min, red when over. **built (Q10)**

## Round 4 (phase 3, 02:30)
- **Back button** - "last channel": cut to the camera that was on before, press again to return (key B). **built (Q11)**
- **Beep when a phone drops mid-show** - a short tone on the control room device (off by default, a switch). **built (Q13)**
- **Copy the show report** - a Copy button on the report sheet (plain text). **built (Q12)**
- **Per-camera "ready" tap** - each camera operator taps a button on their phone ("I'm set") and the ready bar waits for all of them. **later**

## Round 5 (phase 3, 04:00)
- **Close the film link** - a switch "Open / Closed to new guests" (those already in carry on), simpler than a code for "enough guests now". **built (Q14)**
- **Lower third on the program** - the performer's name over the picture. Needs a re-encode of the program, which the design avoids. **later**
- **Operator PIN** - one PIN for the control room's dangerous buttons (purge, band, stop show). **needs you** (decision on how it should feel)

## Round 6 (phase 3, 04:25)
- **README refresh** - the README still described only the phone app and the switcher; it now covers the control room, the pages, the keys and the check tools. **built (Q15)**
- **Per-route access log** (who opened the film link and when, no video) for a show's after-action review. **next**
- **Phone app update nudge** - the ready check names phones running an older app than the server ships. **built (Q16)**

## Round 7 (phase 3, 05:30)
- **Guests in the show report** - who filmed from a link, by name, with their time on the big screen, even after they closed the page (replaces the "access log" idea: no per-request logging, nothing personal kept). **built (Q17)**
- **Report history** - the last 10 show reports kept on disk, a "Past shows" list on the Stream sheet. **built (Q18)**
- **Phone model on the tile** ("Wide (8a)") so you can tell phones apart. **built (Q19)**

## Round 8 (phase 3, 07:00)
- **Relay check in the ready bar** - "guests cannot film: the camera relay (MediaMTX) is not running" before doors, only when the film link is on. **built (Q20)**
- **Check the Pi's own services from the ready bar** (HDMI player running, space for the web view). **built (Q22)**
- **One-tap "Fix it" hints** next to each ready problem: "Choose" for no band, "How" for an old app. **built (Q21)**

## Round 9 (phase 3, 08:25)
- **Morning handover** - one START HERE block at the top of the ledger with what to do first and what is untested. **built (Q23)**
- **Long-press menu on a tile** (rename, keep out, zoom lens) instead of hunting for the gear. **later**
- **Stand-setup guide on the phone** - a level indicator and "is it landscape" tick while you place the phone on its stand. **later**
