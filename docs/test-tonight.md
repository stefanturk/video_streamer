# Tonight's test: phones → Mac → TV, driven from the iPad (no Pi yet)

Everything runs on the Mac. The Pi comes after this works.

## Setup (5 min)

1. **Charge the phones.** The 8a died last time.
2. **Install the new app (0.14)** on each phone: `adb install -r dist/videostreamer-debug.apk`.
3. **Start host.local on the Mac:** `tools/mac_show.sh`. It prints the addresses.
   - `SCREEN=0` plays the program full screen on the laptop instead of the HDMI TV.
   - `NOHDMI=1` gives web only.
   - `LIGHTS=http://host.local/state` uses the mixer levels from stage_lighting (silence logo, Smart).
4. **Point each phone at the Mac.** Either:
   - run the `adb ... --es server http://<mac>:9200` line it prints, or
   - long-press the status text on the phone and type the address.
5. **On the iPad,** open `http://<mac>:9200` (Add to Home Screen for full screen).
6. **Optional:** on a TV browser, laptop or second phone, open `http://<mac>:9200/watch`.

OBS can stay open. The phones use ports 9100+, and OBS keeps 9000/9001.

## What to try, and what "good" looks like

| Try | Good |
|---|---|
| Phones appear as tiles | They show up by themselves within about 5 s, with photos and battery |
| **Start show** | Every phone shows ● REC. A phone opened later starts recording by itself |
| **TVs on** | Within about 2 s the Mac/TV shows a phone. The iPad's top picture follows about 2 s later |
| Auto, every 6 s | Cuts on time. The next tile turns yellow (NEXT) about 2 s before the cut |
| **Tap** a tile | That angle is on the TV in **about half a second**. In Auto, cycling resumes 6 s later |
| **Hold** a tile, then let go | It shows while held and goes straight back when you let go |
| Manual | Stays on your pick |
| Close the app on the on-air phone | Within about 3 s the TV moves to another phone. That tile says "didn't start" if you tap it |
| Phone heat/battery after 15 min | Only the on-air phone streams, so the others should run cooler than in 0.13 |
| Stop show | Every phone stops recording, once. Check the 4K file with `check_recording.sh` |

**Latency check:** film a stopwatch on the Mac screen with the on-air phone. Take a photo of the TV and the stopwatch together.
Target: under 1 s glass to glass on HDMI.

## If something is off

- The iPad says "Lost contact": the Mac's IP changed. Re-run `tools/mac_show.sh` and look at the printed address.
- A phone never goes live: its tile shows "didn't start". Open the app on the phone. The server address is under
  long-press on the status text.
- Debug log: `VS_DEBUG=1 tools/mac_show.sh` writes `/tmp/vsswitch_<angle>.log`.
- No phones nearby: `python3 tools/fake_phone.py --docker --server http://127.0.0.1:9200 --id fake-a --log` stands in for
  one. It long-polls like the app and pushes a real SRT test pattern.
- `out/mac/showlog.jsonl` lists every cut and hold with timestamps.
