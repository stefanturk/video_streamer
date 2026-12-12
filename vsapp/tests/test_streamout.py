"""Stream out (vsapp/streamout.py): the ffmpeg command, the key file (0600 only, keys masked), the engine sink (absent when off), and an
end-to-end run to throwaway local RTMP receivers (never a real destination)."""
import json
import os
import shlex
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from vsapp import streamout
from vsapp.engine import Engine, Sink
from vsapp.streamout import StreamOut, mask, rtmp_cmd

KEY_A = "live_123456789_abcdEFGH"
KEY_B = "IGLive_x9?s_bl=1&s_sw=0&s_vt=ig"


def _d(name, url, key, on=True):
    return {"name": name, "url": url, "key": key, "enabled": on}


class CommandTests(unittest.TestCase):
    def test_none_when_nothing_is_enabled(self):
        self.assertIsNone(rtmp_cmd([]))
        self.assertIsNone(rtmp_cmd([_d("a", "rtmp://h/app", KEY_A, on=False)]))
        self.assertIsNone(rtmp_cmd([_d("a", "rtmp://h/app", "", on=True)]))       # no key: nothing to send to

    def test_one_command_copies_video_aac_audio_tee_to_each(self):
        cmd = rtmp_cmd([_d("a", "rtmp://h.example/live/", KEY_A), _d("b", "rtmps://ig.example:443/rtmp", KEY_B)], "ffmpeg")
        argv = shlex.split(cmd)
        self.assertEqual("ffmpeg", argv[0])
        self.assertEqual(["-f", "mpegts", "-i", "-"], argv[argv.index("-i") - 2:argv.index("-i") + 2])
        self.assertEqual("copy", argv[argv.index("-c:v") + 1])                          # no video re-encode
        self.assertEqual("aac", argv[argv.index("-c:a") + 1])
        self.assertEqual("128k", argv[argv.index("-b:a") + 1])
        self.assertNotIn("-force_key_frames", argv)                                      # copying: the program's own ~1 s keyframes go out
        self.assertEqual("tee", argv[argv.index("-f", argv.index("-c:a")) + 1])
        outs = argv[-1].split("|")
        self.assertEqual(2, len(outs))
        self.assertTrue(outs[0].startswith("[f=flv") and outs[0].endswith("]rtmp://h.example/live/" + KEY_A))
        self.assertTrue(outs[1].endswith("]rtmps://ig.example:443/rtmp/" + KEY_B))
        self.assertIn("onfail=ignore", outs[0])                                          # one destination dropping never stops the other
        self.assertIn("-progress pipe:1", cmd)                                          # the Sink counts frames sent: the status chip

    def test_only_enabled_destinations_are_in_it(self):
        cmd = rtmp_cmd([_d("a", "rtmp://h/app", KEY_A, on=False), _d("b", "rtmps://i/rtmp", KEY_B)])
        self.assertNotIn(KEY_A, cmd); self.assertIn(KEY_B, cmd)

    def test_bad_urls_and_keys_are_refused(self):
        for url, key in (("http://h/app", KEY_A), ("rtmp://h/app x", KEY_A), ("rtmp://h/a|b", KEY_A),
                         ("rtmp://h/app", "a b"), ("rtmp://h/app", "a|b"), ("rtmp://h/app", "a'b"), ("rtmp://h/app", "a\\b")):
            with self.assertRaises(ValueError, msg=(url, key)):
                rtmp_cmd([_d("a", url, key)])


class KeyFileTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "sub", "stream_keys.json")

    def _write(self, mode, body=None):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as fh:
            json.dump(body or {"destinations": [{"name": "Site", "url": "rtmp://h/app", "key": KEY_A},
                                                {"name": "IG", "url": "rtmps://i:443/rtmp", "key": KEY_B}]}, fh)
        os.chmod(self.path, mode)

    def test_env_override_names_the_file(self):
        with mock.patch.dict(os.environ, {"STEEZY_STREAM_KEYS": self.path}):
            self.assertEqual(self.path, streamout.keys_path())
            self.assertEqual(self.path, StreamOut().path)

    def test_missing_file_gives_two_empty_destinations_all_off(self):
        so = StreamOut(self.path)
        self.assertEqual("", so.error)
        self.assertEqual(2, len(so.dests))
        self.assertFalse(so.any_enabled())
        self.assertIsNone(so.command())

    def test_0600_file_is_read_and_nothing_starts_live(self):
        self._write(0o600)
        so = StreamOut(self.path)
        self.assertEqual("", so.error)
        self.assertEqual(["Site", "IG"], [d["name"] for d in so.dests])
        self.assertEqual(KEY_B, so.dests[1]["key"])
        self.assertFalse(so.any_enabled())                                               # "Go live" is never saved

    def test_looser_file_is_refused_and_not_overwritten(self):
        for mode in (0o644, 0o640, 0o604):
            self._write(mode)
            so = StreamOut(self.path)
            self.assertIn("chmod 600", so.error)
            self.assertEqual("", so.dests[0]["key"])
            with self.assertRaises(ValueError):
                so.update(0, key="newkey123")
            with self.assertRaises(ValueError):
                so.update(0, enabled=True)
            so.update(0, enabled=False)                                                  # switching off always works
            with open(self.path) as fh: self.assertIn(KEY_A, fh.read())                               # untouched

    def test_save_writes_0600_in_a_0700_folder(self):
        so = StreamOut(self.path)
        so.update(0, url="rtmp://h/app", key=KEY_A)
        self.assertEqual(0o600, os.stat(self.path).st_mode & 0o777)
        self.assertEqual(0o700, os.stat(os.path.dirname(self.path)).st_mode & 0o777)
        with open(self.path) as fh: saved = json.load(fh)["destinations"][0]
        self.assertEqual({"name", "url", "key"}, set(saved))                           # no "enabled" in the file
        self.assertEqual(KEY_A, StreamOut(self.path).dests[0]["key"])

    def test_empty_key_keeps_the_saved_one(self):
        self._write(0o600)
        so = StreamOut(self.path)
        so.update(0, url="rtmp://other/app", key="")
        self.assertEqual(KEY_A, so.dests[0]["key"])

    def test_go_live_needs_url_and_key_and_changes_the_command(self):
        so = StreamOut(self.path)
        with self.assertRaises(ValueError):
            so.update(1, enabled=True)
        so.update(1, url="rtmps://i:443/rtmp", key=KEY_B)
        self.assertTrue(so.update(1, enabled=True))
        self.assertIn(KEY_B, so.command())
        self.assertTrue(so.update(1, enabled=False))
        self.assertIsNone(so.command())

    def test_public_never_carries_a_key(self):
        self._write(0o600)
        so = StreamOut(self.path)
        so.update(1, enabled=True)
        pub = json.dumps(so.public())
        self.assertNotIn(KEY_A, pub); self.assertNotIn(KEY_B, pub)
        self.assertNotIn(KEY_B[-8:], pub)
        d = so.public()["dests"][1]
        self.assertTrue(d["has_key"]); self.assertTrue(d["enabled"])
        self.assertTrue(d["key_mask"].endswith(KEY_B[-4:]))
        self.assertEqual("", mask("")); self.assertNotIn("abc", mask("abc"))          # a short key shows no characters at all


class _FakeProc:
    def __init__(self, alive=True):
        self.alive = alive

    def poll(self):
        return None if self.alive else 1


class StatusTests(unittest.TestCase):
    def test_chip_states(self):
        s = Sink("rtmp", "x")
        self.assertEqual("off", streamout.status(None, True))
        self.assertEqual("off", streamout.status(s, False))
        self.assertEqual("waiting", streamout.status(s, True))
        s.proc = _FakeProc(); self.assertEqual("connecting", streamout.status(s, True))
        s.frames_out = 12; self.assertEqual("live", streamout.status(s, True))
        s.proc = _FakeProc(False); s.respawns = 1; self.assertEqual("retrying", streamout.status(s, True))


class EngineSinkTests(unittest.TestCase):
    def test_no_stream_out_sink_or_process_by_default(self):
        e = Engine(hdmi_cmd=None)
        self.assertNotIn("rtmp", e.sinks)
        self.assertNotIn("rtmp", e.status()["sinks"])

    def test_sink_comes_and_goes_with_the_command(self):
        e = Engine(hdmi_cmd=None)
        e.set_stream_out("cat")
        s = e.sinks["rtmp"]
        self.assertIsNotNone(s.thread)
        e.set_stream_out("cat")                                                          # same command: same sink, no restart
        self.assertIs(s, e.sinks["rtmp"])
        e.set_stream_out("cat -u")
        self.assertIsNot(s, e.sinks["rtmp"]); self.assertTrue(s.stop.is_set())
        e.set_stream_out(None)
        self.assertNotIn("rtmp", e.sinks)
        self.assertIn("hdmi", e.sinks)                                                   # the others are untouched

    def test_status_never_shows_the_command(self):
        e = Engine(hdmi_cmd=None)
        e.set_stream_out(rtmp_cmd([_d("a", "rtmp://127.0.0.1:1/app", KEY_A)]))
        self.addCleanup(e.set_stream_out, None)
        self.assertNotIn(KEY_A, json.dumps(e.status(), default=str))
        self.assertNotIn(KEY_A, json.dumps(e.health(), default=str))


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name", "-of", "json", path],
                         capture_output=True, text=True, timeout=30).stdout
    streams = {s["codec_type"]: s["codec_name"] for s in json.loads(out or "{}").get("streams", [])}
    keys = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-skip_frame", "nokey", "-show_entries", "frame=pts_time",
                           "-of", "csv=p=0", path], capture_output=True, text=True, timeout=60).stdout.split()
    return streams, [float(k.strip(",")) for k in keys if k.strip(",")]


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
class EndToEndTests(unittest.TestCase):
    """A synthetic program (H.264 with a 1 s GOP like the real one, plus sound) -> the stream-out Sink -> two local RTMP receivers."""

    def test_two_local_receivers_get_h264_aac_with_keyframes_every_2s_or_less(self):
        work = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, work, True)
        prog = os.path.join(work, "prog.ts")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30", "-f", "lavfi",
                        "-i", "sine=frequency=440:sample_rate=48000", "-t", "8", "-c:v", "libx264", "-preset", "ultrafast", "-g", "30",
                        "-bf", "0", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-f", "mpegts", prog], check=True, timeout=60)
        rx, dests = [], []
        for n in range(2):
            port, out = _free_port(), os.path.join(work, f"rx{n}.flv")
            p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-listen", "1", "-timeout", "20", "-i", f"rtmp://127.0.0.1:{port}/live/k{n}",
                                  "-c", "copy", "-f", "flv", out], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            self.addCleanup(lambda p=p: p.poll() is None and p.kill())
            rx.append((p, out)); dests.append(_d(f"rx{n}", f"rtmp://127.0.0.1:{port}/live", f"k{n}"))
        time.sleep(0.8)                                                                  # the receivers are listening
        e = Engine(hdmi_cmd=None)
        e.set_stream_out(rtmp_cmd(dests))
        sink = e.sinks["rtmp"]
        data = open(prog, "rb").read()
        chunk = 188 * 400
        for i in range(0, len(data), chunk):                                             # about 4x real time
            sink.write(data[i:i + chunk]); time.sleep(0.02)
        deadline = time.time() + 20
        while time.time() < deadline and (sink.q.qsize() or sink.proc is None):
            time.sleep(0.1)
        time.sleep(1.0)
        self.assertGreater(sink.frames_out or 0, 100)                                     # -progress reached the Sink (the "live" chip)
        e.set_stream_out(None)                                                           # closes the sender: the receivers finish their files
        for p, out in rx:
            try:
                p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                p.kill()
            streams, keys = _probe(out)
            self.assertEqual({"video": "h264", "audio": "aac"}, streams, out)
            self.assertGreaterEqual(len(keys), 4, keys)
            gaps = [b - a for a, b in zip(keys, keys[1:])]
            self.assertLessEqual(max(gaps), 2.1, gaps)                                   # Instagram asks for a keyframe at least every 2 s


class ServerTests(unittest.TestCase):
    """POST /api/stream_out and /state: the key goes in, only its mask comes out; Go live hands the engine a command, off hands it None."""

    def setUp(self):
        from vsapp.app import App
        from vsapp.registry import Registry
        from vsapp.server import serve
        from vsapp.tests.test_app import FakeAudio, FakeEngine
        self.dir = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.dir, True)
        env = mock.patch.dict(os.environ, {"STEEZY_STREAM_KEYS": os.path.join(self.dir, "keys", "stream_keys.json")})
        env.start(); self.addCleanup(env.stop)
        self.eng = FakeEngine(); self.cmds = []
        self.eng.set_stream_out = self.cmds.append
        self.app = App(os.path.join(self.dir, "s.json"), self.eng, Registry(), FakeAudio(), assets_dir=self.dir)
        self.srv = serve(self.app, port=0, host="127.0.0.1"); self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def post(self, body):
        import urllib.error, urllib.request
        req = urllib.request.Request(self.base + "/api/stream_out", data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def test_save_go_live_and_stop(self):
        code, body = self.post({"i": 1, "url": "rtmps://ig.example:443/rtmp", "key": KEY_B})
        self.assertEqual(200, code, body)
        self.assertNotIn(KEY_B, body)
        so = json.loads(body)["state"]["stream_out"]
        self.assertTrue(so["dests"][1]["has_key"]); self.assertFalse(so["dests"][1]["enabled"]); self.assertEqual("off", so["status"])
        self.assertEqual([None], self.cmds)                                              # saved, not live: no sink
        code, body = self.post({"i": 1, "enabled": True})
        self.assertEqual(200, code, body); self.assertNotIn(KEY_B, body)
        self.assertIn(KEY_B, self.cmds[-1]); self.assertIn("-f tee", self.cmds[-1])
        self.assertEqual(200, self.post({"i": 1, "enabled": False})[0])
        self.assertIsNone(self.cmds[-1])
        import urllib.request
        with urllib.request.urlopen(self.base + "/state", timeout=5) as r:
            self.assertNotIn(KEY_B, r.read().decode())
        with open(self.app.log_path) as fh:
            self.assertNotIn(KEY_B, fh.read())                                           # never in the show log

    def test_bad_requests_are_refused(self):
        self.assertEqual(400, self.post({"i": 5, "url": "rtmp://h/app"})[0])
        self.assertEqual(400, self.post({"i": 0, "url": "http://h/app"})[0])
        self.assertEqual(400, self.post({"i": 0, "enabled": True})[0])                  # no URL or key yet
        self.assertEqual(400, self.post({"i": "0", "url": "rtmp://h/app"})[0])


if __name__ == "__main__":
    unittest.main()
