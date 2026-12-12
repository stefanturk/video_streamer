"""Record the desk's multitrack (stage_lighting's VST2 tap) as one 24-bit mono WAV per channel.

stage_lighting's ui24_audio.VideoTap.send_multitrack() sends each 8 ms block of the chosen mixer channels to 127.0.0.1:9411 as
VST2 packets (format in docs/multitrack.md). This turns them into <folder>/Ch01.wav, Ch02.wav ... one file per channel.

Built like vsswitch/record.py, for the same reasons:
  - a reader thread only receives and queues (bounded); a writer thread writes. A slow or stuck disk can only cost audio (counted as
    drops), never stop the receiving.
  - files are written as <name>.part with the WAV header rewritten and fsynced every SYNC_S, so a pulled plug leaves files that play up
    to the last sync; stop() fixes the header and renames to <name>.
  - it only starts on a real mounted drive with room (record.mount_ok), and stops by itself below the free-space floor.
  - a missing block is filled with silence (and written to gaps.log) so every channel stays sample-aligned with the others.
  - plain RIFF WAV: 6 hours at 48 kHz 24-bit mono is 3.1 GB, under the 4 GB limit; still, a file rotates to Ch01-2.wav at ROTATE_BYTES.
"""
import json
import math
import os
import queue
import shutil
import socket
import struct
import threading
import time
from typing import Callable, Dict, List, NamedTuple, Optional

from vsswitch import record as _record

try:
    import audioop                      # C-speed peak of a block (Python up to 3.12, which the Pi runs)
except ImportError:                      # removed in 3.13
    audioop = None

PORT = 9411
HEADER = struct.Struct("<4sIIBBBB")     # magic, seq, rate, channels, bits, source, first_channel
SYNC_S = 2.0                            # a power cut loses at most this much: headers rewritten + fsync this often
CHECK_S = 5.0                           # free space and the drive are checked this often
ROTATE_BYTES = int(3.9 * 10 ** 9)       # start Ch01-2.wav before a plain WAV's 4 GB limit
MAX_FILL_S = 60.0                       # a hole longer than this is not filled from block numbers (see _place)
LATE_BLOCKS = 64                        # a block number this far behind is a late duplicate; further is the lights restarting
SEQ_MOD = 1 << 32


class Packet(NamedTuple):
    seq: int
    rate: int
    channels: int
    first: int
    frames: int
    pcm: bytes


def parse_vst2(data: bytes) -> Optional[Packet]:
    """A whole VST2 packet -> Packet, anything else -> None."""
    if len(data) <= HEADER.size:
        return None
    magic, seq, rate, ch, bits, _src, first = HEADER.unpack_from(data)
    pcm = data[HEADER.size:]
    if magic != b"VST2" or bits != 24 or ch < 1 or first < 1 or first + ch - 1 > 255 or not (8000 <= rate <= 192000):
        return None
    if len(pcm) % (3 * ch):
        return None
    return Packet(seq, rate, ch, first, len(pcm) // (3 * ch), bytes(pcm))


def encode_s24(values) -> bytes:
    return b"".join(int(v & 0xFFFFFF).to_bytes(3, "little") for v in values)


def decode_s24(data: bytes) -> List[int]:
    out = []
    for i in range(0, len(data) - 2, 3):
        v = data[i] | (data[i + 1] << 8) | (data[i + 2] << 16)
        out.append(v - (1 << 24) if v & 0x800000 else v)
    return out


FULL_SCALE = 1 << 23                     # a 24-bit sample
QUIET_LIMIT_DB = 50.0                    # the Ableton loader's rule: a channel this far below the loudest of its show is "nothing plugged in"
NEED_DBFS = -40.0                        # and only when something in the show really was loud: with nothing to compare against, keep it all


def peak_of(mono: bytes) -> int:
    """The biggest absolute sample in a block of mono 24-bit PCM."""
    if audioop is not None:
        return audioop.max(mono, 3)
    return max((abs(v) for v in decode_s24(mono)), default=0)


def _dbfs(peak: int) -> Optional[float]:
    return None if peak <= 0 else 20.0 * math.log10(peak / FULL_SCALE)


def find_dead(peaks: Dict[int, int], protect=(), limit_db: float = QUIET_LIMIT_DB, need_dbfs: float = NEED_DBFS) -> List[int]:
    """The channels of one show that look unplugged: digitally silent, or more than `limit_db` below the loudest (same rule as
    ableton_loader/audio.py find_quiet). `protect` channels (the show mix) are never named, and nothing is named unless the loudest channel
    reached `need_dbfs`: a muted soundcheck keeps all its channels."""
    db = {ch: _dbfs(p) for ch, p in peaks.items()}
    loud = [d for d in db.values() if d is not None]
    if not loud or max(loud) < need_dbfs:
        return []
    top = max(loud)
    return sorted(ch for ch, d in db.items() if ch not in protect and (d is None or top - d > limit_db))


def split_channels(pcm: bytes, n: int, which=None) -> List[bytes]:
    """Interleaved 24-bit samples of n channels -> the mono byte strings of the channels at positions `which` (all of them by default).
    Six C-level slices per channel, no per-sample Python; a channel not asked for costs nothing."""
    if n == 1:
        return [pcm]
    stride = 3 * n
    out = []
    for c in (range(n) if which is None else which):
        b0, b1, b2 = pcm[3 * c::stride], pcm[3 * c + 1::stride], pcm[3 * c + 2::stride]
        mono = bytearray(3 * len(b0))
        mono[0::3], mono[1::3], mono[2::3] = b0, b1, b2
        out.append(bytes(mono))
    return out


def default_name(channel: int, part: int) -> str:
    return f"Ch{channel:02d}.wav" if part == 1 else f"Ch{channel:02d}-{part}.wav"


def wav_header(rate: int, data_bytes: int) -> bytes:
    """Canonical 44-byte header: PCM (format 1), mono, 24-bit."""
    return (b"RIFF" + struct.pack("<I", 36 + data_bytes) + b"WAVE" +
            b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 3, 3, 24) +
            b"data" + struct.pack("<I", data_bytes))


class _Track:
    """One channel's current file."""

    def __init__(self, channel, part, path, fh, rate):
        self.channel, self.part, self.path, self.fh, self.rate = channel, part, path, fh, rate
        self.data = 0


class _Stream:
    """One run of channels (first, count) as the lights send it: where its next block goes on the shared timeline."""

    def __init__(self):
        self.pos = 0                # blocks written for these channels so far
        self.last_t = None


class MultitrackRecorder:
    def __init__(self, port: int = PORT, host: str = "127.0.0.1", sock_factory: Optional[Callable] = None,
                 name: Callable[[int, int], str] = default_name, floor_bytes: int = 20 * 10 ** 9, allow_root: bool = False,
                 free: Callable[[str], int] = lambda p: shutil.disk_usage(p).free, mount_ok: Optional[Callable[[str], bool]] = None,
                 opener: Optional[Callable] = None, max_packets: int = 4096, sync_s: float = SYNC_S, check_s: float = CHECK_S,
                 rotate_bytes: int = ROTATE_BYTES, now: Callable[[], float] = time.monotonic, log: Callable = lambda *a: None,
                 trash: Optional[Callable[[List[str], str], str]] = None, protect=(), quiet_limit_db: float = QUIET_LIMIT_DB,
                 first_channel: int = 1):
        self.port, self.host, self.name, self.floor, self.free = port, host, name, floor_bytes, free
        self.allow_root = allow_root
        self.first_channel = max(1, int(first_channel))     # channels below it (the mixer's own mixes) are received but never written
        self.mount_ok = mount_ok or (lambda p: _record.mount_ok(p, self.allow_root))
        self.sock_factory = sock_factory or self._udp
        self.opener = opener or (lambda p: open(p, "w+b"))
        self.max_packets, self.sync_s, self.check_s, self.rotate_bytes = max_packets, sync_s, check_s, rotate_bytes
        self.now, self.log = now, log
        self.trash, self.protect, self.quiet_limit_db = trash, tuple(protect), quiet_limit_db   # no trash: nothing is ever dropped
        self.lock = threading.Lock()
        self.folder = ""
        self.running = False
        self._reset()
        self._sock = None
        self._q: "queue.Queue" = queue.Queue(maxsize=max_packets)
        self._stop = threading.Event()
        self._reader: Optional[threading.Thread] = None
        self._writer: Optional[threading.Thread] = None

    def _reset(self):
        self.tracks: Dict[int, _Track] = {}
        self.streams: Dict[tuple, _Stream] = {}
        self.origin = None          # (seq, pos): block number seq sits at timeline position pos
        self.bytes = self.drops = self.gaps = self.lost = self.late = self.bad = self.received = self.syncs = 0
        self.stopped: Optional[str] = None
        self.last_error: Optional[str] = None
        self._gaplog = None
        self.peaks: Dict[int, int] = {}                 # channel -> biggest absolute sample so far (all its parts)
        self.finals: Dict[int, List[str]] = {}          # channel -> the finished files
        self.dropped: List[int] = []                    # channels the 50 dB check sent to the trash at the last stop

    def _udp(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)     # ~1 s of 32 channels: rides out a scheduling hiccup
        except OSError:
            pass
        s.bind((self.host, self.port))
        self.port = s.getsockname()[1]
        s.settimeout(0.2)
        return s

    # --- control ----------------------------------------------------------------------------------
    def recover_parts(self, folder: str) -> int:
        """Finish the channel files an earlier, cut-off show left as `ChNN.wav.part` (the service stopped or the power went mid-show; the
        header is synced every few seconds, so each one plays). Looks in every `<show>/<show> Audio` folder beside this show's AND in this one:
        at start() nothing of ours is writing yet, and a show resumed after a restart must not reopen (and empty) its own half-written files.
        Never replaces a .wav: a name taken becomes `ChNN-recovered.wav`. Returns how many files it finished."""
        mine = os.path.dirname(os.path.abspath(folder))
        if os.path.basename(folder.rstrip(os.sep)) != os.path.basename(mine) + " Audio":
            return 0                                                  # not the <show>/<show> Audio layout: not ours to scan
        root, done = os.path.dirname(mine), 0
        try:
            shows = sorted(os.listdir(root))
        except OSError:
            return 0
        for show in shows:
            audio = os.path.join(root, show, show + " Audio")
            if not os.path.isdir(audio):
                continue
            for name in sorted(os.listdir(audio)):
                if not (name.startswith("Ch") and name.endswith(".wav.part")):
                    continue
                final, n = os.path.join(audio, name[:-5]), 1
                while os.path.exists(final):
                    final = os.path.join(audio, name[:-9] + ("-recovered" if n == 1 else f"-recovered{n}") + ".wav"); n += 1
                try:
                    os.replace(os.path.join(audio, name), final); done += 1
                except OSError as e:
                    self.log("multitrack: could not finish", os.path.join(audio, name), e)
        if done:
            self.log(f"multitrack: finished {done} audio files an earlier show left unfinished")
        return done

    def start(self, folder: str) -> str:
        """Record into `folder` (e.g. "<drive>/<show> Audio"; created, its parent must exist). "" = recording, else why not."""
        self.stop()
        parent = os.path.dirname(os.path.abspath(folder))
        if not os.path.isdir(parent):
            return "recording folder not found: is the drive plugged in and mounted?"
        if not self.mount_ok(parent):
            return "no recording drive: the multitrack is not recording"
        try:
            if self.free(parent) < self.floor:
                return "not enough space on the recording drive"
            os.makedirs(folder, exist_ok=True)
        except OSError as e:
            return f"cannot create the audio folder: {e}"
        try:
            self.recover_parts(folder)
        except OSError:
            pass                                                      # never stops a new show from recording
        try:
            sock = self.sock_factory()
        except OSError as e:
            return f"cannot listen for the multitrack on port {self.port}: {e}"
        with self.lock:
            self._reset()
            self.folder, self._sock, self.running = folder, sock, True
            self._q = queue.Queue(maxsize=self.max_packets)
            self._stop = threading.Event()
        self._reader = threading.Thread(target=self._read_loop, daemon=True, name="multitrack-rx")
        self._writer = threading.Thread(target=self._write_loop, daemon=True, name="multitrack-wr")
        self._reader.start(); self._writer.start()
        self.log("multitrack: recording into", folder)
        return ""

    def stop(self):
        """Finish every file (header, fsync, .part -> .wav). Safe to call any time, any number of times."""
        reader, writer = self._reader, self._writer
        if reader is None and writer is None:
            return
        self._stop.set()
        if reader is not None:
            reader.join(timeout=5)
        try:
            self._q.put(None, timeout=5)                # the writer drains what was received, then finishes
        except queue.Full:
            pass
        if writer is not None:
            writer.join(timeout=30)
        finished = writer is None or not writer.is_alive()
        self._reader = self._writer = None
        self._close_sock()
        self.running = False
        if finished:
            try:
                self._prune()
            except OSError as e:
                self.log("multitrack: could not check for dead channels:", e)
            try:
                if self.folder:
                    os.rmdir(self.folder)                  # only an EMPTY folder goes: no audio arrived, so there is nothing to keep or explain
            except OSError:
                pass

    def _prune(self):
        """After a NORMAL stop only (never a recording that stopped by itself or had a write error): channels nothing was plugged into go to
        the trash (find_dead), and `audio-dropped.json` in the audio folder says which and why. Nothing happens without a trash."""
        if self.trash is None or self.stopped is not None or self.last_error or not self.peaks:
            return
        dead = find_dead(self.peaks, self.protect, self.quiet_limit_db)
        paths = [f for ch in dead for f in self.finals.get(ch, [])]
        if not dead or not paths:
            return
        top = max(d for d in (_dbfs(p) for p in self.peaks.values()) if d is not None)
        rows = []
        for ch in dead:
            d = _dbfs(self.peaks[ch])
            rows.append({"channel": ch, "file": os.path.basename(self.finals[ch][0]), "peak_dbfs": None if d is None else round(d, 1),
                         "why": "silent" if d is None else f"{top - d:.0f} dB below the loudest channel"})
        if not self.trash(paths, "dead channel"):
            self.log("multitrack: the dead channels could not be moved to the trash, kept")
            return
        self.dropped = dead
        tmp = os.path.join(self.folder, "audio-dropped.json.tmp")
        with open(tmp, "w") as fh:
            json.dump({"limit_db": self.quiet_limit_db, "loudest_dbfs": round(top, 1), "dropped": rows}, fh, indent=1)
        os.replace(tmp, os.path.join(self.folder, "audio-dropped.json"))
        self.log(f"multitrack: kept {len(self.peaks) - len(dead)} channels, {len(dead)} dead ones went to the trash:", dead)

    def status(self) -> dict:
        with self.lock:
            return {"running": self.running, "folder": self.folder, "channels": sorted(self.tracks),
                    "bytes": self.bytes, "drops": self.drops, "gaps": self.gaps, "lost": self.lost, "late": self.late,
                    "bad": self.bad, "received": self.received, "syncs": self.syncs, "stopped": self.stopped,
                    "last_error": self.last_error, "files": sorted(os.path.basename(t.path) for t in self.tracks.values()),
                    "dropped": list(self.dropped)}

    # --- the reader thread: receive and queue, nothing else ---------------------------------------
    def _read_loop(self):
        sock, q, stop = self._sock, self._q, self._stop
        while not stop.is_set():
            try:
                data = sock.recv(65536)
            except socket.timeout:
                continue
            except OSError as e:
                if not stop.is_set():
                    self.last_error = f"receive: {e}"
                    time.sleep(0.05)
                continue
            self.received += 1
            try:
                q.put_nowait(data)
            except queue.Full:
                self.drops += 1

    def _close_sock(self):
        s, self._sock = self._sock, None
        if s is not None:
            try:
                s.close()
            except OSError:
                pass

    # --- the writer thread ------------------------------------------------------------------------
    def _write_loop(self):
        q = self._q
        last_sync = last_check = self.now()
        while True:
            try:
                data = q.get(timeout=0.1)
            except queue.Empty:
                data = False
            if data is None:
                break
            if self.stopped is None:
                now = self.now()
                if now - last_check >= self.check_s:
                    last_check = now
                    self._check_disk()
                if self.stopped is None and data:
                    try:
                        self._packet(data)
                    except OSError as e:
                        self._fail("disk error", f"write: {e}")
                if self.stopped is None and self.now() - last_sync >= self.sync_s:
                    last_sync = self.now()
                    self._sync_all()
                if self.stopped is not None:
                    self._finish_all()
                    self._stop.set()                    # the reader stops receiving; stop() is still how the app finds out
                    self.running = False
        self._finish_all()

    def _fail(self, why, err=None):
        self.stopped = why
        if err:
            self.last_error = err
        self.log("multitrack: stopped,", why, err or "")

    def _check_disk(self):
        try:
            if not self.mount_ok(self.folder):
                self._fail("drive gone")
            elif self.free(self.folder) < self.floor:
                self._fail("disk floor", "disk below the free-space floor")
        except OSError as e:
            self._fail("disk error", f"free space: {e}")

    def _packet(self, data):
        p = parse_vst2(data)
        if p is None:
            self.bad += 1
            return
        key = (p.first, p.channels)
        st = self.streams.get(key)
        new = st is None
        if new:
            st = self.streams[key] = _Stream()
        pos = self._place(p, st, new)
        if pos is None:
            return
        block = 3 * p.frames
        # the channels of this packet that are recorded: from first_channel up, plus the protected ones (the show mix, which the Pi puts on
        # the USB camera's file, vsapp/deskmux.py)
        which = [i for i in range(p.channels) if p.first + i >= self.first_channel or (p.first + i) in self.protect]
        if not which:
            st.pos = pos + 1; st.last_t = self.now()
            return
        chans = [p.first + i for i in which]
        if pos > st.pos:
            fill = pos - st.pos
            if not new:
                self.gaps += 1; self.lost += fill
            for ch in chans:
                self._silence(ch, p.rate, fill * block)
        for ch, mono in zip(chans, split_channels(p.pcm, p.channels, which)):
            self._write(ch, p.rate, mono)
        st.pos = pos + 1
        st.last_t = self.now()

    def _place(self, p, st, new):
        """Where this block goes on the shared timeline (None = drop it). Block numbers are shared by every run of one block, so
        position = origin_pos + (seq - origin_seq). A hole is filled up to MAX_FILL_S; a jump past that, or backwards past
        LATE_BLOCKS, is the lights restarting (numbering from 0 again): re-anchor, and fill only the wall-clock time it was away."""
        if self.origin is None:
            self.origin = (p.seq, 0)
        oseq, opos = self.origin
        d = (p.seq - oseq) % SEQ_MOD
        pos = opos + d if d < SEQ_MOD // 2 else opos - (SEQ_MOD - d)
        max_fill = int(MAX_FILL_S * p.rate / max(p.frames, 1))
        expected = st.pos
        if new:
            if 0 < pos - expected <= max_fill:
                self._gap_line(p, expected, pos, "starts late, padded")
                return pos
            if pos == expected:
                return pos
        elif pos == expected:
            return pos
        elif expected < pos <= expected + max_fill:
            self._gap_line(p, expected, pos)
            return pos
        elif expected - LATE_BLOCKS <= pos < expected:
            self.late += 1
            return None
        # the sender restarted (or jumped absurdly): pick up where this run is, plus the time it was away
        away = 0
        if st.last_t is not None:
            away = max(0, min(max_fill, int((self.now() - st.last_t) * p.rate / max(p.frames, 1)) - 1))
        self.origin = (p.seq, expected + away)
        self._gap_line(p, expected, expected + away, f"restart (block {p.seq}), filled {away} by the clock")
        if away:
            self.gaps += 1; self.lost += away
        return expected + away

    def _gap_line(self, p, expected, got, note=""):
        """gaps.log: time, which channels, expected / got (timeline blocks), lost blocks."""
        try:
            if self._gaplog is None:
                self._gaplog = open(os.path.join(self.folder, "gaps.log"), "a")
            self._gaplog.write("%s\tch %d-%d\texpected %d\tgot %d\tlost %d%s\n" % (
                time.strftime("%Y-%m-%d %H:%M:%S"), p.first, p.first + p.channels - 1, expected, got, max(0, got - expected),
                ("\t" + note) if note else ""))
            self._gaplog.flush()
        except OSError as e:
            self.last_error = f"gaps.log: {e}"

    def _track(self, ch, rate) -> _Track:
        t = self.tracks.get(ch)
        if t is None:
            t = self._open(ch, 1, rate)
        return t

    def _open(self, ch, part, rate) -> _Track:
        path = os.path.join(self.folder, self.name(ch, part))
        fh = self.opener(path + ".part")
        fh.write(wav_header(rate, 0))
        t = _Track(ch, part, path, fh, rate)
        with self.lock:
            self.tracks[ch] = t
        return t

    def _write(self, ch, rate, mono):
        t = self._track(ch, rate)
        if t.data + len(mono) > self.rotate_bytes and t.data:
            self._finish(t)
            t = self._open(ch, t.part + 1, rate)
        t.fh.write(mono)
        t.data += len(mono)
        self.bytes += len(mono)
        pk = peak_of(mono)
        if pk > self.peaks.get(ch, -1):
            self.peaks[ch] = pk

    def _silence(self, ch, rate, nbytes):
        chunk = 3 * rate                                    # a second at a time: a long hole never needs a huge buffer
        while nbytes > 0:
            n = min(chunk, nbytes)
            self._write(ch, rate, bytes(n))
            nbytes -= n

    def _sync(self, t: _Track):
        """Header sizes to what is written, then onto the disk: the .part plays up to here whatever happens next."""
        fh = t.fh
        fh.seek(4); fh.write(struct.pack("<I", 36 + t.data))
        fh.seek(40); fh.write(struct.pack("<I", t.data))
        fh.seek(0, 2)
        fh.flush()
        try:
            os.fsync(fh.fileno())
        except (OSError, AttributeError, ValueError):
            pass

    def _sync_all(self):
        try:
            for t in list(self.tracks.values()):
                self._sync(t)
            self.syncs += 1
        except OSError as e:
            self._fail("disk error", f"sync: {e}")

    def _finish(self, t: _Track):
        try:
            self._sync(t)
        except OSError as e:
            self.last_error = self.last_error or f"finish: {e}"
        try:
            t.fh.close()
        except OSError:
            pass
        try:
            final, n = t.path, 1
            while os.path.exists(final):                     # an earlier recording in this folder is never replaced
                n += 1
                stem, ext = os.path.splitext(t.path)
                final = f"{stem}-r{n}{ext}"
            os.replace(t.path + ".part", final)
            self.finals.setdefault(t.channel, []).append(final)
        except OSError as e:
            self.last_error = self.last_error or f"rename: {e}"

    def _finish_all(self):
        for t in list(self.tracks.values()):
            if not getattr(t, "done", False):
                t.done = True
                self._finish(t)
        if self._gaplog is not None:
            try:
                self._gaplog.close()
            except OSError:
                pass
            self._gaplog = None
