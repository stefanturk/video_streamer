"""Run the switcher: listen for the phones (SRT), cut between live ones every N seconds, write one MPEG-TS to stdout.

  python3 -m vsswitch.run --src horns=9000 --src wide=9001 --hold 6 | ffplay -fflags nobuffer -i -
  python3 -m vsswitch.run --file a=red.ts --file b=blue.ts --hold 2 > out.ts         (dev: replay files in real time)

On the Mac the ffmpeg here has no libsrt, so add --docker (uses the videostreamer-receiver image). On the Pi use plain ffmpeg.
Each phone is received by one `ffmpeg -c copy` listener that is restarted whenever the phone drops, so late starts and
reconnects just work. Needs only the Python standard library."""
import argparse
import os
import queue
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time

from .core import FrameWatch, Splitter, Switcher


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def listener_cmd(port, ffmpeg_cmd, latency_ms=300):
    """The SRT listener for one angle -> (argv, cleanup argv or None, persistent).
    Native ffmpeg: one process per phone connection (it exits when the phone hangs up; we restart it).
    Docker (Mac): one long-lived named container with the restart loop inside, because `docker run` takes a second or more
    and an on-demand phone must find the port open again almost at once."""
    args = ["-hide_banner", "-nostdin", "-loglevel", "error", "-probesize", "65536", "-analyzeduration", "0",
            "-i", f"srt://0.0.0.0:{port}?mode=listener&latency={int(latency_ms) * 1000}", "-map", "0:v:0", "-c", "copy",
            "-flush_packets", "1", "-f", "mpegts", "-"]
    base = shlex.split(ffmpeg_cmd.format(port=port))
    if base[:2] == ["docker", "run"] and base[-1] == "ffmpeg":
        name = f"vs-srt-{port}"
        loop = "while :; do " + " ".join(shlex.quote(x) for x in ["ffmpeg"] + args) + "; sleep 0.05; done"
        return ["docker", "run", "--name", name] + base[2:-1] + ["sh", "-c", loop], ["docker", "rm", "-f", name], True
    return base + args, None, False


def srt_reader(name, port, ffmpeg_cmd, q, stop, latency_ms=300, tap=None):
    argv, cleanup, persistent = listener_cmd(port, ffmpeg_cmd, latency_ms)
    if cleanup:
        subprocess.run(cleanup, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)    # a leftover from a crash
    while not stop.is_set():
        log(f"[{name}] waiting for phone on port {port}")
        err = open(f"/tmp/vsswitch_{name}.log", "w") if os.environ.get("VS_DEBUG") else subprocess.DEVNULL
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err)
        done = threading.Event()               # set when THIS pass is over, so its helper thread ends with it (one per pass used to pile up)

        def _stopper(proc=p, done=done):       # a blocked read must not keep the listener (or its container) alive after stop
            while not done.is_set():
                if stop.wait(0.5):
                    proc.kill()
                    if cleanup:
                        subprocess.run(cleanup, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return
        threading.Thread(target=_stopper, daemon=True).start()
        sp = Splitter()
        try:
            while not stop.is_set():
                data = p.stdout.read1(188 * 64) if hasattr(p.stdout, "read1") else p.stdout.read(188 * 64)
                if not data:
                    break
                if tap is not None:
                    tap(name, data)                  # the recorder gets every byte we receive, picked or not (it never blocks)
                for f in sp.feed(data):
                    q.put((name, f))
        finally:
            done.set()
            p.kill(); p.wait()
            p.stdout.close()                        # every pass leaked this pipe: after 1024 of them the Pi's app could not open a file (2026-12-19)
            if err is not subprocess.DEVNULL:
                err.close()
        if cleanup:
            subprocess.run(cleanup, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not stop.is_set():
            log(f"[{name}] phone disconnected")
            time.sleep(0.1 if not persistent else 1.0)


def pull_cmd(url, ffmpeg_cmd="ffmpeg"):
    """Read an angle that we call (a guest's camera on MediaMTX) and copy its video to MPEG-TS on stdout."""
    pre = ["-rtsp_transport", "tcp"] if url.startswith("rtsp://") else []
    return shlex.split(ffmpeg_cmd) + ["-hide_banner", "-nostdin", "-loglevel", "error", "-fflags", "nobuffer",
                                      "-probesize", "65536", "-analyzeduration", "0"] + pre + \
        ["-i", url, "-map", "0:v:0", "-c", "copy", "-flush_packets", "1", "-f", "mpegts", "-"]


def pull_reader(name, url, ffmpeg_cmd, q, stop, retry_s=1.0, tap=None):
    """Like srt_reader, for a source we connect to: ffmpeg exits while nobody publishes there, so try again every retry_s."""
    argv = pull_cmd(url, ffmpeg_cmd)
    cur = [None]

    def _stopper():                        # one for the reader's life: a blocked read must not outlive stop
        stop.wait()
        if cur[0] is not None:
            cur[0].kill()
    threading.Thread(target=_stopper, daemon=True).start()
    while not stop.is_set():
        p = cur[0] = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if stop.is_set():
            p.kill()
        sp = Splitter()
        with p.stdout:
            while not stop.is_set():
                data = p.stdout.read1(188 * 64) if hasattr(p.stdout, "read1") else p.stdout.read(188 * 64)
                if not data:
                    break
                if tap is not None:
                    tap(name, data)
                for f in sp.feed(data):
                    q.put((name, f))
        p.kill(); p.wait()
        stop.wait(retry_s)


def webcam_cmd(device, size=(1920, 1080), ffmpeg_cmd="ffmpeg", fps=30, v4l2_cmd="v4l2-ctl", buffers=4, native=False):
    """A USB camera or HDMI capture dongle (v4l2) that makes its own H.264: ask it for that at `size` and copy it, no re-encoding.
    Read by v4l2-ctl with `buffers` buffers (2026-11-22, measured on the Pi: ffmpeg's own v4l2 reader takes every buffer the dongle
    offers, ~600 MB a camera; 4 buffers is ~70 MB), piped to ffmpeg, which stamps the raw H.264 with the wall clock so a long 4K
    recording stays in step with the desk's sound. Runs as one `sh -c` pipeline (webcam_reader kills its whole process group).
    "avfoundation:0" is the Mac stand-in (the built-in camera, which has no H.264, so there we encode with a keyframe every second)."""
    w, h = size
    head = shlex.split(ffmpeg_cmd) + ["-hide_banner", "-nostdin", "-loglevel", "error"]
    if device.startswith("avfoundation:"):
        return head + ["-f", "avfoundation", "-framerate", str(fps), "-i", device.split(":", 1)[1], "-map", "0:v:0", "-c:v", "libx264",
                       "-preset", "ultrafast", "-tune", "zerolatency", "-g", str(fps), "-pix_fmt", "yuv420p", "-flush_packets", "1", "-f", "mpegts", "-"]
    if native:
        # 2026-11-25: ffmpeg's own v4l2 reader gets the camera's real frame times from the driver. Measured on the Pi, 4K, 20 s: 30.11 fps,
        # longest gap 38 ms. The v4l2-ctl pipe (below) arrives in bursts and got 29.36 fps, 7 gaps over 60 ms, longest 200 ms: the stutter.
        # Its price is memory (~600 MB a camera), so only the first USB camera reads this way.
        return head + ["-f", "v4l2", "-input_format", "h264", "-video_size", f"{w}x{h}", "-framerate", str(fps), "-i", device,
                       "-map", "0:v:0", "-c", "copy", "-flush_packets", "1", "-f", "mpegts", "-"]
    v4l = shlex.split(v4l2_cmd)
    setup = v4l + ["-d", device, f"--set-fmt-video=width={w},height={h},pixelformat=H264", f"--set-parm={fps}"]
    cam = v4l + ["-d", device, f"--stream-mmap={int(buffers)}", "--stream-to=-"]
    ff = head + ["-use_wallclock_as_timestamps", "1", "-probesize", "2M", "-f", "h264", "-i", "-",
                 "-map", "0:v:0", "-c", "copy", "-flush_packets", "1", "-f", "mpegts", "-"]
    q = lambda argv: " ".join(shlex.quote(x) for x in argv)
    return ["sh", "-c", f"{q(setup)} && exec {q(cam)} | {q(ff)}"]


def _kill_group(p):
    """The camera pipeline is a shell with two children: kill all of them, not just the shell."""
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except (OSError, AttributeError):
        p.kill()


def cam_nice_prefix(environ=None, which=shutil.which) -> list:
    """`nice -n -N` in front of the USB camera pipeline when the service asks (VS_CAM_NICE=-N, 1..10, needs CAP_SYS_NICE): the camera's frames
    must win the CPU over the live preview work (2026-12-01: frames were lost while phones reconnected and mediamtx took the CPU).
    A bad value, no `nice`, or no permission (GNU nice then only warns and runs the command) leaves everything as it was."""
    v = str((os.environ if environ is None else environ).get("VS_CAM_NICE", "")).strip()
    if not re.fullmatch(r"-(10|[1-9])", v) or not which("nice"):
        return []
    return ["nice", "-n", v]


def camera_controls_for(table, device) -> list:
    """The settings to put back on this camera: [(control, value)]. `table` is {"default": {...}, "<part of the by-id name, e.g. the serial>": {...}};
    "default" applies to every camera first, then any entry whose key appears in `device`'s name (so a specific entry wins). Nonsense is skipped."""
    if not isinstance(table, dict):
        return []
    merged = {}
    for key in sorted((k for k in table if isinstance(k, str)), key=lambda k: k != "default"):      # default first, specific entries after
        ctrls = table[key]
        if not isinstance(ctrls, dict) or not (key == "default" or (key and key in str(device))):
            continue
        for name, val in ctrls.items():
            if isinstance(name, str) and re.fullmatch(r"[a-z0-9_]+", name) and isinstance(val, int) and not isinstance(val, bool):
                merged[name] = val
    return list(merged.items())


def apply_camera_controls(device, controls, v4l2_cmd="v4l2-ctl", run=None):
    """Set each control with its own v4l2-ctl call (an unknown control on one camera must not stop the others). Best effort: never raises."""
    run = run or (lambda argv, **kw: subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5).returncode)
    for name, val in controls:
        try:
            run(shlex.split(v4l2_cmd) + ["-d", device, f"--set-ctrl={name}={int(val)}"])
        except Exception:
            pass


def webcam_reader(name, device, size, ffmpeg_cmd, q, stop, retry_s=1.0, tap=None, lost=None, v4l2_cmd="v4l2-ctl", native=None, controls=None):
    """Like pull_reader, for a camera on a USB port: the pipeline exits while it is unplugged, so try again every retry_s.
    lost(name, n, gap_s) hears about frames that went missing before they reached the recorder (the camera's own buffer overflowed
    because the machine was too busy): the recorder's counters can't see those."""
    argv = webcam_cmd(device, size, ffmpeg_cmd, v4l2_cmd=v4l2_cmd, native=(name == "usb") if native is None else native)
    group = argv[0] == "sh"
    argv = cam_nice_prefix() + argv            # the whole pipeline (v4l2-ctl and ffmpeg) inherits it; killpg still reaches every member
    cur = [None]

    def _stopper():
        stop.wait()
        if cur[0] is not None:
            _kill_group(cur[0]) if group else cur[0].kill()
    threading.Thread(target=_stopper, daemon=True).start()
    while not stop.is_set():
        if controls is not None and os.path.exists(device):   # zoom, fixed frame rate: the camera forgets them on every replug, so put them back each start (not while its node is gone: a half-enumerated camera hangs each call)
            apply_camera_controls(device, camera_controls_for(controls() if callable(controls) else controls, device), v4l2_cmd)
        p = cur[0] = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      start_new_session=group)
        if stop.is_set():
            _kill_group(p) if group else p.kill()
        sp = Splitter(); fw = FrameWatch()
        with p.stdout:
            while not stop.is_set():
                data = p.stdout.read1(188 * 64) if hasattr(p.stdout, "read1") else p.stdout.read(188 * 64)
                if not data:
                    break
                if tap is not None:
                    tap(name, data)
                for f in sp.feed(data):
                    if lost is not None:
                        n = fw.feed(f.pts)
                        if n:
                            try:
                                lost(name, n, fw.last_gap_s)
                            except Exception:
                                pass
                    q.put((name, f))
        _kill_group(p) if group else p.kill()
        p.wait()
        node_was_there = os.path.exists(device)
        end = time.monotonic() + retry_s
        while not stop.is_set() and time.monotonic() < end:     # the pause is cut short the moment a missing camera node comes back (a re-enumeration takes the node away for ~15 s)
            stop.wait(0.1)
            if not node_was_there and os.path.exists(device):
                break


def file_reader(name, path, q, stop, loop=True):
    """Replay a .ts file in real time (loops; timestamps restart each loop, like a reconnect). The backdrop and logo play through this.
    The file is parsed ONCE: re-parsing at every wrap took 2.55 s for the 65 MB backdrop on the Pi, longer than the switch's dead_after,
    so each loop the backdrop went 'dead' and the camera underneath flashed on air (2026-11-22)."""
    with open(path, "rb") as fh:
        data = fh.read()
    sp = Splitter(); frames = sp.feed(data) + sp.flush()
    del data
    if not frames:
        return
    while not stop.is_set():
        t0 = time.monotonic(); p0 = frames[0].pts
        for f in frames:
            if stop.is_set():
                return
            due = t0 + ((f.pts - p0) & ((1 << 33) - 1)) / 90000
            time.sleep(max(0, due - time.monotonic()))
            q.put((name, f))
        if not loop:
            return


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", action="append", default=[], metavar="NAME=PORT", help="SRT listener port for an angle")
    ap.add_argument("--file", action="append", default=[], metavar="NAME=PATH", help="replay a .ts file as an angle (dev)")
    ap.add_argument("--hold", type=float, default=6.0)
    ap.add_argument("--dead-after", type=float, default=2.0)
    ap.add_argument("--docker", action="store_true", help="run each ffmpeg listener in the videostreamer-receiver container")
    ap.add_argument("--ffmpeg-cmd", default=None)
    ap.add_argument("--seconds", type=float, default=0, help="stop after this long (0 = run until killed)")
    a = ap.parse_args(argv)
    cmd = a.ffmpeg_cmd or ("docker run --rm -p {port}:{port}/udp videostreamer-receiver ffmpeg" if a.docker else "ffmpeg")
    q: "queue.Queue" = queue.Queue(maxsize=2000)
    stop = threading.Event()
    for s in a.src:
        n, port = s.split("=", 1)
        threading.Thread(target=srt_reader, args=(n, int(port), cmd, q, stop), daemon=True).start()
    for s in a.file:
        n, path = s.split("=", 1)
        threading.Thread(target=file_reader, args=(n, path, q, stop), daemon=True).start()
    sw = Switcher(hold=a.hold, dead_after=a.dead_after)
    out = sys.stdout.buffer
    start = time.monotonic(); last_status = 0.0; last_cur = None
    try:
        while not stop.is_set():
            if a.seconds and time.monotonic() - start > a.seconds:
                break
            try:
                name, f = q.get(timeout=0.5)
            except queue.Empty:
                f = None
            if f is not None:
                for pkt in sw.on_frame(name, f):
                    out.write(pkt)
                out.flush()
            st = sw.status()
            if st["current"] != last_cur or time.monotonic() - last_status > 5:
                log(f"live={st['live']} showing={st['current']}")
                last_cur = st["current"]; last_status = time.monotonic()
    except (BrokenPipeError, KeyboardInterrupt):
        pass
    stop.set()


if __name__ == "__main__":
    main()
