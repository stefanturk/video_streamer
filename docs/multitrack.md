# Multitrack audio: every desk input as its own 24-bit WAV

The lights already read every channel of the mixer Ui24R over USB (`stage_lighting/ui24_audio.py`). The
multitrack tap sends the channels you choose to video_streamer on the same machine, and
`vsswitch/multitrack.py` writes each one to its own 24-bit mono WAV: the 22 inputs (USB channels 11-32) plus the
main mix.

```
lights (ui24_audio.VideoTap.send_multitrack)  --UDP 127.0.0.1:9411, VST2-->  MultitrackRecorder  -->  <show> Audio/Ch01.wav ...
```

The stereo show sound for the video (VST1 on port 9410, `vsapp/showaudio.py`) stays as it is. VST2 uses its own
port because the stereo relay already owns 9410.

## Recording follows what is plugged in (2026-12-03)

There is no control for it. The recorder is always listening during a show and only makes files when audio arrives:

- **mixer** (many channels): channels 1-32 as above, the show mix is 7+8, inputs 11-32.
- **A 2-channel input (USB Aux)**: the lights send the same sound as VST2 channels 1+2 (`source` = 2, 384-frame packets,
  `VideoTap._aux_record`), so it is recorded as `Ch01.wav` + `Ch02.wav`. That pair is the stream: it is filed as
  `<set> Full Show Audio Stream.wav`, and the 50 dB dead-channel check protects it (`protect` = the map's stream pair).
- **Nothing plugged in**: no packets, no files, an empty audio folder is removed at Stop, no warning.

One copy of the stream: when the USB camera's file (`usb.mp4`, made by `vsapp/deskmux.py`) already carries the stream pair, `show.json`
marks those channel files `carried` and the Mac filer keeps them out of sight under `.video_streamer/stream/` instead of making a
visible Full Show file.

## Packet format (VST2)

One 16-byte header, then the samples. All numbers are little-endian.

| bytes | field         | type | meaning                                                                 |
|-------|---------------|------|-------------------------------------------------------------------------|
| 0-3   | magic         | 4s   | `b"VST2"`                                                               |
| 4-7   | seq           | u32  | block number, +1 per 384-frame block. Every packet of one block has the same seq |
| 8-11  | rate          | u32  | 48000                                                                   |
| 12    | channels      | u8   | how many channels are in this packet                                   |
| 13    | bits          | u8   | 24                                                                      |
| 14    | source        | u8   | 1 = desk                                                                |
| 15    | first_channel | u8   | the desk channel (1-based) of the first channel in this packet         |
| 16-   | samples       |      | interleaved 24-bit signed LE: frame 0 ch first..last, frame 1 ...      |

A packet holds one run of channels that sit next to each other. `[1, 2, 11, ..., 32]` is two runs, so two
packets per block (2 and 22 channels, both with the same seq). If a run is too big for one datagram it is split
into near-equal channel ranges. On Linux (Pi, router) the limit is 65,507 bytes, which fits 56 channels at 384
frames. macOS refuses datagrams over 9,216 bytes (`sysctl net.inet.udp.maxdgram`), so there the 22 inputs go as
4 packets (6, 6, 5, 5 channels). The recorder doesn't care how a block was split.

Samples are float32 from the desk, clipped to +/-1.0 and scaled by 8,388,607, so -8,388,608 never appears. At 32
channels that is about 4.6 MB/s.

## Turning it on (lights side)

Leave it off until you've tested it. When it's off, the tap costs one empty-list check per block.

1. Merge branch `multitrack-tap` of stage_lighting (commit "ui24_audio: 24-bit multitrack video tap (VST2)").
2. In `settings.json`, in the `ui24` section, add the channels you want. Use the mix's USB channels and the inputs:

   ```json
   "ui24": { "video_tap_multitrack": [1, 2, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22,
                                      23, 24, 25, 26, 27, 28, 29, 30, 31, 32] }
   ```

   Use whichever USB channels carry the main L/R on your desk (the stereo tap's `video_tap_channels` default is
   `[1, 2]`). `[]` or leaving the key out turns it off. Junk values are ignored, and channels the interface
   doesn't have are skipped.
3. Restart the audio source (it reads the setting when the Ui24 source opens). Counters live on
   `ui24_audio.TAP`: `mt_sent`, `mt_dropped`, `mt_seq`.

## Starting the recorder (video_streamer side)

`MultitrackRecorder` is not wired into the app yet, because another change to `vsapp/app.py` is in progress.
This is how to wire it in.

```python
from vsswitch.multitrack import MultitrackRecorder

mt = MultitrackRecorder(port=9411, floor_bytes=20 * 10**9, allow_root=False, log=print)

# Start show
why = mt.start(os.path.join(drive_root, f"{show} Audio"))   # "" = recording, else a reason to show on the iPad
# Stop show
mt.stop()
# anywhere, e.g. /status
mt.status()   # running, folder, channels, bytes, drops, gaps, lost, late, bad, received, syncs, stopped, last_error, files
```

- `start(folder)` creates `folder`. Its parent must already exist and must pass `vsswitch.record.mount_ok` (a real
  mounted drive, not RAM, and not the root filesystem unless `allow_root=True`), with at least `floor_bytes`
  free. Otherwise it returns the reason and records nothing.
- Use the same drive, floor and `allow_root` as the video `Recorder`, so both stop at the same floor.
- File names come from `name(channel, part)`. The default is `Ch01.wav`, then `Ch01-2.wav` after rotation. Pass
  your own to name channels after the input list (`name=lambda ch, part: f"{labels[ch]}.wav"`).
- `stop()` can be called at any time, as many times as you like. It writes what was already received, fixes every
  header, fsyncs, and renames `*.wav.part` to `*.wav`.
- If it stops by itself, `status()["running"]` turns False and `stopped` says why: `"disk floor"`, `"drive gone"`
  or `"disk error"`, with `last_error` giving details. The files it already wrote are finished and renamed. Show
  this on the iPad the same way as the video recorder's `stopped`.

## What lands on the disk

```
<show> Audio/
  Ch01.wav  Ch02.wav  Ch11.wav ... Ch32.wav     one 24-bit mono 48 kHz PCM WAV per channel
  gaps.log                                     only if something was missing
```

- **Power cut:** while recording, the files are `ChNN.wav.part`. Every 2 s (`SYNC_S`) each header's RIFF and data
  sizes are rewritten and fsynced, so a `.part` is a valid WAV that plays up to the last sync. Rename it to `.wav`
  by hand after a crash.
- **Missing blocks:** the gap is filled with silence on every channel of that packet, so all channels stay
  sample-aligned. `gaps.log` gets one tab-separated line: time, channels, expected block, got block, blocks lost.
  Gaps of up to 60 s are filled by block count. If the lights restart, numbering starts again from 0. The
  recorder spots that (a big jump back or forward) and fills only the wall-clock time the lights were away, up
  to 60 s. A late duplicate (up to 64 blocks behind) is dropped and counted in `late`.
- **Channel that starts late:** if the first packet seen for a run is a few blocks after the others, the run is
  padded with silence to line up. This is logged as "starts late".
- **Size:** 48 kHz x 3 bytes = 144 KB/s per channel, about 518 MB/hour, 3.1 GB for 6 hours. That stays under the
  4 GB plain-WAV limit, so no RF64. Each file still rotates to `-2`, `-3` at 3.9 GB to be safe.
- **Slow disk:** a reader thread only receives into a bounded queue (4096 packets, about 16 s with mix + inputs
  on Linux). The writer thread writes. If the disk stalls longer than the queue lasts, packets are dropped and
  counted in `drops`. Receiving never blocks.

## Tested here (no hardware)

- `python3 hil/test_video_tap_multitrack.py` (stage_lighting): exact 24-bit packing, clipping, interleave order,
  channel subsets, packet size, seq, splitting under both datagram limits, drops on a full or broken socket, and a
  real loopback send.
- `python3 -m pytest -q vsswitch/tests/test_multitrack.py` (video_streamer): parsing, 24-bit decode, per-channel
  files, a header that is correct while still recording (checked with Python's `wave`), `.part` rename,
  gap -> silence + `gaps.log`, late start, restart, rotation, disk floor, write error, writer-queue overflow
  counted not blocking, and a real loopback socket.

## What the owner must test on the real rig

None of these were run. They need the desk, the Pi/router and the lights.

1. **The lights stay smooth with the tap on.** Turn on `video_tap_multitrack` with all 24 channels, run a show
   scene and the beat lights for 10+ minutes, and compare frame timing and `/diag` with the tap off. Then run
   `python3 hil/test_video_tap.py` and `python3 hil/test_video_tap_multitrack.py` on the box. Packing is about
   one numpy pass over 384x24 floats per 8 ms block, but on the router CPU that is the thing to measure.
2. **Channel map.** Speak into one mic at a time and check that the matching `ChNN.wav` moves. Check that the
   main mix is on the USB channels you put in the list.
3. **A real 1-hour recording.** Start show, play for an hour, stop show. Check `status()` (`drops`, `gaps`,
   `lost`, `bad` should all be 0, or explained in `gaps.log`). Then check that every file is about 518 MB, that
   they open in a DAW at 24-bit 48 kHz, and that they line up with each other and with the video.
4. **Pull the plug once (on a test drive, not the show SSD).** The `.part` files should play up to about 2 s
   before the cut.
5. **Disk floor.** Point it at a nearly full test stick with a high `floor_bytes`. It should stop by itself and
   report "disk floor".
6. **Receive buffer.** If `drops` stays at 0 but `gaps` shows up under load, raise `net.core.rmem_max` on the Pi
   (the recorder asks for a 4 MB `SO_RCVBUF`, and Linux caps it at `rmem_max`).
