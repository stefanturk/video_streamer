"""python3 -m vsapp [--sim]   -> the Video Streamer server on http://localhost:9200

On the Pi:   python3 -m vsapp --settings /home/pi/video_streamer/settings.json --hdmi-cmd "mpv ..."
On the Mac:  python3 -m vsapp --sim        (fake phones, fake band, no Pi needed)"""
import argparse
import os
import socket
import signal
import subprocess
import sys
import threading
import time

from .app import App
from .audio import LightsAudio, SimAudio
from .engine import Engine
from .registry import Registry
from . import net, realcert
from .server import serve, serve_tls, serve_tls_fallback

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Low-latency HDMI player presets (program TS on stdin). --untimed + nobuffer = show frames as they arrive.
MPV_BASE = "mpv --no-terminal --really-quiet --profile=low-latency --untimed --no-cache --demuxer-lavf-o=fflags=+nobuffer --fs --keep-open=no"
HDMI_PRESETS = {
    "mac": MPV_BASE + " -",
    # the sound goes out of the same HDMI port, named outright: on "auto" mpv could pick the the mixer's own USB playback
    "pi": MPV_BASE + " --vo=gpu --gpu-context=drm --hwdec=v4l2m2m-copy --audio-device=alsa/hdmi:CARD=vc4hdmi0,DEV=0 --audio-buffer=0.15 -",
    "pi2": MPV_BASE + " --vo=gpu --gpu-context=drm --drm-connector=1 --hwdec=v4l2m2m-copy --audio-device=alsa/hdmi:CARD=vc4hdmi1,DEV=0 --audio-buffer=0.15 -",
}


def default_hls_dir() -> str:
    """RAM on the Pi (no SD-card wear), out/hls elsewhere."""
    if os.path.isdir("/dev/shm"):
        return "/dev/shm/video_lan_hls"
    return os.path.join(HERE, "out", "hls")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="vsapp")
    ap.add_argument("--port", type=int, default=9200)
    ap.add_argument("--settings", default=None, help="default: settings.json here (with --sim: in the sim dir)")
    ap.add_argument("--assets", default=os.path.join(HERE, "assets"))
    ap.add_argument("--srt-base", type=int, default=9000, help="first SRT port; one per angle")
    ap.add_argument("--show-audio", type=int, default=0, metavar="PORT", help="mux the show's sound (stage_lighting's tap, UDP on 127.0.0.1:PORT, 9410) into the program; 0 = off")
    ap.add_argument("--lights", default="http://127.0.0.1:9000/state", help="stage_lighting /state (mixer levels)")
    ap.add_argument("--hdmi-cmd", default=None, help="player that reads MPEG-TS on stdin, e.g. 'mpv --vo=drm -'")
    ap.add_argument("--hdmi", choices=sorted(HDMI_PRESETS), help="use a low-latency mpv preset for the HDMI output")
    ap.add_argument("--hls-dir", default=None, help="where the web/iPad program segments go (default: RAM on the Pi)")
    ap.add_argument("--also-port", type=int, action="append", default=[], help="listen here too (80 on the Pi, for a bare http://<address>)")
    ap.add_argument("--public-port", type=int, default=None, help="port people reach us on (80 behind nginx on the Pi)")
    ap.add_argument("--webrtc-srt", default=None, help="MediaMTX SRT address for the iPad's WebRTC preview, e.g. srt://127.0.0.1:8890")
    ap.add_argument("--tls-port", type=int, default=0, help="https port for guests' /join page (443 on the Pi and the Mac; 0 = off)")
    ap.add_argument("--tls-fallback", type=int, default=0, help="https port to use instead when --tls-port is taken or refused (the Mac uses 9443; 0 = no fallback)")
    ap.add_argument("--guest-read", default="rtsp://127.0.0.1:8554", help="where MediaMTX serves a guest's camera")
    ap.add_argument("--whip", default="http://127.0.0.1:8889", help="MediaMTX's WebRTC address (guests publish there)")
    ap.add_argument("--mtx-api", default="http://127.0.0.1:9997", help="MediaMTX's control API (a new film tab kicks the old one)")
    ap.add_argument("--stream-cmd", default=None, help="command that reads MPEG-TS on stdin for stream-out")
    ap.add_argument("--ffmpeg-cmd", default="ffmpeg")
    ap.add_argument("--docker", action="store_true", help="Mac: run the SRT listeners in the videostreamer-receiver image")
    ap.add_argument("--record-dir", default=None, help="record everything the Pi receives here, one folder per show (a mounted drive, not the SD card)")
    ap.add_argument("--record-floor-gb", type=float, default=20.0, help="stop recording below this much free space")
    ap.add_argument("--record-allow-root", action="store_true", help="allow --record-dir on the root filesystem (a Pi that boots from its SSD)")
    ap.add_argument("--drives", action="store_true",
                    help="the Pi picks its recording drive itself: PI RECORD, else a lent drive you approved, else --record-dir (the SD card, last resort); "
                         "phones' videos follow it through the stores named pirecord / guest / sd")
    ap.add_argument("--drive-tool", default=None, help="tools/pi_drive.sh as installed for sudo (default /usr/local/sbin/vs-pi-drive)")
    ap.add_argument("--store", action="append", default=[], metavar="ID=URL,KEYFILE",
                    help="a storage helper on this Pi where phones send their 4K, e.g. pi=http://127.0.0.1:9300,/home/stefan/.video_streamer_helper/key "
                         "(repeatable; the first is the default destination)")
    ap.add_argument("--multitrack-port", type=int, default=0, help="record the desk's channels (24-bit WAV per channel, from stage_lighting's VST2 tap) beside the video; 0 = off, 9411 is the usual port")
    ap.add_argument("--webcam", default="", metavar="DEVICE", help="use this camera instead of looking in /dev/v4l/by-id (avfoundation:0 = the Mac's own, for tests)")
    ap.add_argument("--no-webcam", action="store_true", help="do not look for a USB camera")
    ap.add_argument("--sim", action="store_true", help="fake phones + fake band for development")
    ap.add_argument("--sim-dir", default=os.path.join(HERE, "out", "sim"))
    ap.add_argument("--sim-phones", type=int, default=3, help="how many fake phones (1-8)")
    ap.add_argument("--srt-latency", type=int, default=80, help="SRT receive latency in ms")
    a = ap.parse_args(argv)

    ffmpeg_cmd = a.ffmpeg_cmd
    if a.docker:
        ffmpeg_cmd = "docker run --rm -p {port}:{port}/udp videostreamer-receiver ffmpeg"
    sim_files = {}
    assets_dir, settings = a.assets, a.settings or os.path.join(HERE, "settings.json")
    audio = None
    if a.sim:
        from . import sim
        print("building sim media (first run takes a few seconds)...", flush=True)
        m = sim.build(a.sim_dir, n=max(1, min(8, a.sim_phones)))
        sim_files, assets_dir = m["files"], m["assets"]
        settings = a.settings or os.path.join(a.sim_dir, "settings.json")
        audio = SimAudio(channels=12)
    else:
        audio = LightsAudio(a.lights); audio.start()

    hdmi_cmd = a.hdmi_cmd or (HDMI_PRESETS[a.hdmi] if a.hdmi else None)
    recorder = None
    sd_root = os.path.expanduser(a.record_dir) if a.record_dir else ""
    if a.record_dir or a.drives:
        from vsswitch.record import Recorder
        recorder = Recorder(sd_root, floor_bytes=int(a.record_floor_gb * 1e9), allow_root=a.record_allow_root)
    relay = None
    if a.show_audio:
        import threading as _th
        from vsapp.showaudio import Relay
        relay = Relay()
        _th.Thread(target=relay.listen, args=(a.show_audio,), daemon=True).start()
    engine = Engine(recorder=recorder, ffmpeg_cmd=ffmpeg_cmd, hdmi_cmd=hdmi_cmd, stream_cmd=a.stream_cmd, sim_files=sim_files, srt_latency_ms=a.srt_latency,
                    hls_dir=a.hls_dir or default_hls_dir(), webrtc_srt=a.webrtc_srt, show_audio=relay)
    engine.start()
    app = App(settings, engine, Registry(), audio, assets_dir=assets_dir, srt_base=a.srt_base if not a.sim else 9300)
    from . import audio_map as _audio_map
    app.audio_map_path = _audio_map.DEFAULT_PATH     # 2026-12-02: the desk's channel list shared with the lights (~/.config/steezy/audio_map.json)
    if relay is not None:
        relay.on_event = app.sound_pause             # each pause in the show sound is logged with the Pi's state at that moment
    from .turn import TurnClient, load_credentials
    _cf = load_credentials()                       # the Pi's own 0600 file; without it internet guests simply get no relay
    if _cf:
        app.turn = TurnClient(*_cf)
    if a.record_dir or a.drives:
        from vsapp.uploads import GuestUploads
        from vsswitch.record import mount_ok as _mount_ok
        # the root filesystem is allowed for the SD-card folder only, never for a drive's folder under an empty mount point
        sd_real = os.path.realpath(sd_root) if sd_root else None
        app.uploads = GuestUploads(sd_root or None, floor_bytes=int(a.record_floor_gb * 1e9),
                                   mount_ok=lambda p: _mount_ok(p, a.record_allow_root and os.path.realpath(p) == sd_real),
                                   log=lambda *x: app.log("guest_upload", info=" ".join(str(i) for i in x)))
        app.uploads.show_tag = app.show_tag
    drive_scanner = None
    if a.drives:
        from .drives import DriveManager, DriveScanner, TOOL, format_with_tool, list_drives, run_tool
        tool = a.drive_tool or TOOL
        app.enable_drives(DriveManager(sd_root=sd_root, floor_gb=a.record_floor_gb, sd_name="the SD card" if a.record_allow_root else "the record folder"),
                          run=lambda args: run_tool(args, tool), fmt=lambda dev, uuid, label: format_with_tool(dev, uuid, label, tool),
                          sd_allow_root=a.record_allow_root)
        drive_scanner = DriveScanner(app, lambda: list_drives(approved=app.approved_drives()))
        app.drive_rescan = drive_scanner.scan
    for spec in a.store:
        tid, _, rest = spec.partition("=")
        url, _, keyfile = rest.partition(",")
        try:
            key = open(os.path.expanduser(keyfile)).read().strip() if keyfile else ""
        except OSError:
            key = ""                           # the helper has not made its key yet: the link just stays "not answering" until a restart
        app.add_store(tid.strip(), url.strip(), key)
    if app.uploads:
        app.uploads.sweep()                    # stray .part files left by a restart
    if a.multitrack_port and a.record_dir:
        from vsswitch.multitrack import MultitrackRecorder
        _show_mix = tuple(_audio_map.stream_channels(app.audio_map()))          # the shared list's show mix, as this start found it
        _udp = MultitrackRecorder(port=a.multitrack_port, floor_bytes=int(a.record_floor_gb * 1e9), allow_root=a.record_allow_root, log=print,
                                  trash=app.trash_put, protect=_show_mix)               # the 50 dB check: dead channels wait 24 h in the trash
        from vsswitch.alsarec import AlsaRecorder, ChosenRecorder       # the same channels from ALSA's shared capture (settings multitrack_source: udp | alsa | both)
        _alsa = AlsaRecorder(device=str(app.s.get("multitrack_device") or "desk_shared"), ffmpeg_cmd=a.ffmpeg_cmd, protect=_show_mix,
                             floor_bytes=int(a.record_floor_gb * 1e9), allow_root=a.record_allow_root, log=print)
        app.multitrack = ChosenRecorder(_udp, _alsa, lambda: app.s.get("multitrack_source") or "udp")
        from .deskname import read_names
        app.desk_names = read_names            # the desk's channel names for the WAVs (listen only)
    from .textlogo import make as _make_text_logo
    app.corner_logo_ok = not sys.platform.startswith("linux")     # the Pi: the corner logo overlay lags the show (program ffmpeg at a full core); the Mac keeps it
    app.filters_ok = not sys.platform.startswith("linux")        # live picture effects: the Mac only (like the corner logo, they re-encode the program)
    app.start_beat()                             # the pulsing filters follow the music's beat (needs the show sound; Mac only)
    app._sync_corner_logo()
    app.seed_default_backdrop()                  # a band with no loop video gets the generic moving backdrop (Mac only, once)                      # a saved 'on' from before does nothing on the Pi
    app.make_text_logo = _make_text_logo         # a typed band without a logo gets its name as one (needs ffmpeg with drawtext)
    app.text_logos_check()                       # a made card with B-frames or the wrong size is made again
    from .health import HealthMonitor
    tele_dir = os.path.join(os.path.dirname(os.path.abspath(settings)), "telemetry")
    app.health = HealthMonitor(engine, None if a.sim else tele_dir, app.read_rig, mtx_api=a.mtx_api)
    _elog = engine.log
    def _engine_log(*x, _hm=app.health):         # the logo stage and the mux say why they gave up: that belongs on the history too
        msg = " ".join(str(i) for i in x); print(msg, flush=True); _elog(*x)
        _hm.event("LOGO" if msg.startswith("logo") else "SOUND" if msg.startswith("show sound") else "ENGINE", 2, msg[:300])
    engine.log = _engine_log
    if engine.mux is not None:
        engine.mux.log = _engine_log
    health_stop = threading.Event()
    threading.Thread(target=app.health.run, args=(health_stop,), daemon=True, name="health").start()
    app.http_port = a.port
    app.public_port = a.public_port or (80 if 80 in a.also_port else None)
    app.guest_read, app.whip_base, app.mtx_api = a.guest_read, a.whip, a.mtx_api
    srv = serve(app, a.port)
    extra = [serve(app, p) for p in a.also_port]
    if a.tls_port:
        ips = [ip for ip in net.local_ips() if not ip.startswith("127.")]
        try:
            cert, key = net.ensure_cert(os.path.dirname(os.path.abspath(settings)), ips, hostname=socket.gethostname().split('.')[0])
            app.real_cert = realcert.RealCert(app.s.get("tls_real_cert") or "", app.s.get("tls_real_key") or "", app.s.get("tls_real_name") or "",
                                              log=lambda m: print(m, flush=True))
            tsrv, tport = serve_tls_fallback(app, a.tls_port, a.tls_fallback, cert, key, real=app.real_cert)
            extra.append(tsrv)
            app.tls_port, app.join_urls = tport, net.join_urls(tport, ips)
            print(f"guests join at {app.join_urls[0]}", flush=True)
        except (OSError, subprocess.CalledProcessError) as e:     # port taken, no openssl: the show runs, guests can't join
            print(f"no guest page (https port {a.tls_port}): {e}", flush=True)
    if a.sim:
        if not app.s["band"]:
            app.set_band(m["band"])
        n = max(1, min(8, a.sim_phones))
        sim.start_phones(f"http://127.0.0.1:{a.port}", m["snaps"], n)
        time.sleep(1.5)
        for pid, name, chans in sim.angle_names(n):
            if pid in app.s["angles"] and app.s["angles"][pid]["name"] in ("Pixel 8a", "Pixel 7a"):
                app.set_angle(pid, {"name": name, "audio_channels": chans})
    if not a.no_webcam and not a.sim:
        from .webcam import Scanner, cycle_port
        threading.Thread(target=Scanner(app, pinned=a.webcam, revive=lambda p: (app.log("usb_revive", port=f"{p[0]} port {p[1]}"), cycle_port(p)),
                                        recording=app.recording_now, saved_port=app.usb_cam_port, save_port=app.set_usb_cam_port, gone_after=7).run, args=(stop_cam := threading.Event(), 3.0), daemon=True).start()   # looks every 3 s: a camera plugged in later is an angle within seconds; 21 s away before it is called unplugged
    stop = threading.Event()
    if drive_scanner is not None:
        threading.Thread(target=drive_scanner.run, args=(stop,), daemon=True, name="drives").start()
    print(f"Video Streamer on http://localhost:{a.port}  (settings: {settings})", flush=True)
    print("show after the restart:", app.resume_after_restart() or "none was on", flush=True)       # resume, or end a show nobody has filmed for 10 min
    signal.signal(signal.SIGTERM, lambda *_: stop.set())       # systemd / pkill: shut down cleanly (Docker listeners too)
    try:
        app.run_forever(stop)
    except KeyboardInterrupt:
        pass
    stop.set(); health_stop.set(); app.health.tm.close(); app.finish_recordings(); engine.stop(); srv.shutdown()
    for x in extra:
        x.shutdown()


if __name__ == "__main__":
    main()
