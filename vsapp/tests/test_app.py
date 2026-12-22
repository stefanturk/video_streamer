import json
import shutil
from vsapp import deskmux as deskmux_mod
import types
import os
import tempfile
import threading
import time
import json
import unittest

from vsapp import autosend as autosend_mod
from vsapp import sender as sender_mod
from vsapp import setnames
from vsapp.app import App, DEFAULTS
from vsapp.registry import Registry


class FakeEngine:
    def __init__(self):
        self.calls = []; self.defined = {}; self.output = "neither"
    sizes = None; live = None; keyframes = None; drive = False
    def define(self, name, kind, port=None, path=None, size=None):
        self.defined[name] = (kind, port, path); self.calls.append(("define", name))
        if size is not None:
            (self.sizes if self.sizes is not None else self.__dict__.setdefault("sizes", {})).update({name: tuple(size)})
    def key_frame(self, name): return (self.keyframes or {}).get(name)
    def undefine(self, name): self.defined.pop(name, None); self.calls.append(("undefine", name))
    def set_output(self, m): self.output = m; self.calls.append(("output", m))
    def set_control(self, m): self.calls.append(("control", m))
    def pick(self, n): self.calls.append(("pick", n)); self.current = n      # cuts land at once
    def set_override(self, n): self.calls.append(("override", n))
    def set_fallback(self, n): self.calls.append(("fallback", n))
    def set_logo(self, path, width=None): self.calls.append(("corner_logo", path, width))
    current = None
    def status(self): return {"current": self.current, "live": list(self.live or []), "output": self.output}
    def set_streaming(self, names): self.calls.append(("streaming", set(names)))
    def last(self, kind): return [c for c in self.calls if c[0] == kind][-1][1]
    rec_on = False; rec_why = ""
    def record_start(self, show_id): self.calls.append(("record_start", show_id)); self.rec_on = not self.rec_why; return self.rec_why
    def record_stop(self): self.calls.append(("record_stop",)); self.rec_on = False
    def record_status(self): return {"recording": self.rec_on, "stopped": None, "sources": {}}


class FakeAudio:
    def __init__(self): self.v = ([0.1] * 4, False); online = True
    def get(self): return self.v


def autosend_start(show):
    from vsapp import autosend
    return autosend.show_start(show)


def rep(pid="p1", **kw):
    r = {"id": pid, "model": "Pixel 8a", "battery_pct": 80, "recording": True, "streaming": True, "stream_ok": True, "tilt_deg": 0}
    r.update(kw); return r


class AppTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.t = [1000.0]
        self.eng = FakeEngine(); self.audio = FakeAudio()
        self.path = os.path.join(self.dir, "settings.json")
        self.app = App(self.path, self.eng, Registry(now=lambda: self.t[0]), self.audio, assets_dir=os.path.join(self.dir, "assets"),
                       now=lambda: self.t[0], srt_base=9000)
        self.app.s["sync_until"] = 1e12                              # 2026-11-30: copying waits for "Start syncing"; these tests are about what happens after it

    # --- 2026-12-12: going on air from Off Air must not leave the control room on the logo ---------------------------------------------------
    def _on_air_setup(self, silent=True):
        self.eng.live = ["logo", "a", "b"]
        self.app.report(rep("a"), "1.2.3.4"); self.app.report(rep("b"), "1.2.3.4")
        self.app._silent = silent                                                    # a test show with no music: the room is quiet

    def _tick(self, n=1, step=1.0):
        for _ in range(n):
            self.t[0] += step; self.app.report(rep("a"), "1.2.3.4"); self.app.report(rep("b"), "1.2.3.4"); self.app._decide()

    def test_going_on_air_in_a_quiet_room_puts_a_camera_up_instead_of_staying_on_the_logo(self):
        """A test show: Off Air to Record and Stream, the program stayed on the logo because the room was quiet (Auto backdrop)."""
        for mode in ("stream", "record"):
            self.app.set_mode("logo"); self.eng.current = "logo"; self.app._decision = None
            self._on_air_setup(True)
            self.app.set_mode(mode); self._tick(3)
            self.assertIn(self.eng.current, ("a", "b"), mode)                         # a camera came up
            self.assertFalse(self.app.state()["director"]["logo"])

    def test_leaving_off_air_always_goes_to_the_first_camera_whatever_the_backdrop_setting_or_the_room(self):
        """2026-12-12: the rule is unconditional, like Off Air always bringing the logo up. The default is the first camera in the iPad's tile order."""
        self.eng.live = ["logo", "a", "b"]
        self.app.report(rep("a"), "1.2.3.4"); self.app.report(rep("b"), "1.2.3.4")
        self.app.s["angles"]["b"]["order"] = -1                                     # b is the first tile
        for control in ("auto", "manual"):
          self.app.set_control(control)
          for auto in (True, False):
            for silent in (True, False):
                for mode in ("stream", "record", "recordonly"):
                    for tapped in (False, True):
                        with self.subTest(control=control, auto_backdrop=auto, quiet=silent, mode=mode, logo_tapped=tapped):
                            self.app.set_mode("logo"); self.eng.current = "logo"; self.app._decision = None
                            self.app.set_auto_backdrop(auto) if hasattr(self.app, "set_auto_backdrop") else self.app.director.set_auto_backdrop(auto)
                            self.app._silent = silent
                            if tapped:
                                self.app.director.tap("logo"); self._tick(1)           # the logo was tapped while Off Air
                            self.app.set_mode(mode)
                            if mode == "recordonly":
                                self._tick(3)                                           # nothing streams: only the rule about the logo is checked below
                                continue
                            self._tick(3)
                            self.assertEqual("b", self.eng.current)
                            self.assertFalse(self.app.state()["director"]["logo"])

    def test_the_first_camera_is_not_streaming_yet_so_the_first_live_one_goes_up_and_the_program_says_so(self):
        self.eng.live = ["logo", "a", "b"]
        self.app.report(rep("a"), "1.2.3.4"); self.app.report(rep("b"), "1.2.3.4")
        self.app.s["angles"]["a"]["order"] = -1; self.app.s["angles"]["a"]["name"] = "Front"; self.app.s["angles"]["b"]["name"] = "Side"
        self.app._silent = False
        self.t[0] += 600                                                             # a has not been heard from for a long time
        self.app.set_mode("stream")
        for _ in range(3):                                                           # only b is in contact
            self.t[0] += 1; self.app.report(rep("b"), "1.2.3.4"); self.app._decide()
        self.assertEqual("b", self.eng.current)
        n = self.app.state()["program_note"]
        self.assertEqual("default_down", n["why"]); self.assertIn("Front", n["text"]); self.assertIn("Side", n["text"])
        for _ in range(3):                                                           # Front comes up: the note goes away
            self.t[0] += 1; self.app.report(rep("a"), "1.2.3.4"); self.app.report(rep("b"), "1.2.3.4"); self.app._decide()
        self.assertEqual("", self.app.state()["program_note"]["why"])

    def test_after_the_grace_the_quiet_brings_the_logo_back_as_ever_and_the_window_says_when(self):
        self._on_air_setup(True)
        self.app.set_mode("stream"); self._tick(2)
        self.assertIn(self.eng.current, ("a", "b"))
        back = self.app.state()["director"]["logo_back_in"]
        self.assertIsNotNone(back); self.assertGreater(back, 0)                       # "quiet: logo back in N s"
        self._tick(int(self.app.s["interval"]) + 3)
        self.assertTrue(self.app.state()["director"]["logo"])                          # the usual rule: silence shows the backdrop

    def test_the_program_says_why_it_is_on_the_logo_while_live(self):
        self._on_air_setup(True)
        self.app.set_mode("stream"); self._tick(int(self.app.s["interval"]) + 4)      # the grace is over, the room is still quiet
        self.assertTrue(self.app.state()["director"]["logo"]); self.eng.current = "logo"      # the fake engine does not apply overrides: the real one shows the logo now
        n = self.app.state()["program_note"]
        self.assertEqual("quiet", n["why"]); self.assertIn("quiet", n["text"])
        # no camera at all that may be live: USB cameras that only record in 4K, phones not connected
        app2 = self.app
        for aid in list(app2.s["angles"]): app2.s["angles"][aid]["enabled"] = False   # kept out of the stream
        self.app._silent = False; self._tick(3); self.eng.current = "logo"
        n = self.app.state()["program_note"]
        self.assertEqual("no_camera", n["why"]); self.assertIn("no camera has a picture", n["text"])

    def test_a_phone_in_contact_that_sends_no_picture_is_named_not_a_vague_wait(self):
        """2026-12-12: a phone that kept reporting but never streamed was asked for every 16 s while the logo held; the note said "waiting for the first picture"."""
        self.eng.live = ["logo"]                                                        # nothing is arriving from it
        self.app.report(rep("a", streaming=False, stream_ok=False), "1.2.3.4"); self.app.s["angles"]["a"]["name"] = "Pixel 7a"
        self.app._silent = False
        self.app.set_mode("stream"); self._tick(1)
        for _ in range(8):
            self.t[0] += 1; self.app.report(rep("a", streaming=False, stream_ok=False), "1.2.3.4"); self.app._decide()
        self.eng.current = "logo"
        n = self.app.state()["program_note"]
        self.assertEqual("no_picture", n["why"]); self.assertIn("Pixel 7a", n["text"]); self.assertIn("no picture", n["text"])
        self.eng.live = ["logo", "a"]; self.assertEqual("waiting", self.app.state()["program_note"]["why"])    # the picture is there: just the cut to come

    def test_off_air_has_no_program_note(self):
        self._on_air_setup(True)
        self.assertEqual("", self.app.state()["program_note"]["why"])

    def test_the_logo_log_says_why_it_came_on_and_left(self):
        a = self.app
        a._why_logo(True, 2.0, True, False)                         # quiet: the lights' clock ran out
        a._why_logo(False, 0.1, True, False)                        # a short click woke it
        a._why_logo(True, 2.0, True, False)
        a._why_logo(False, None, False, None)                       # the feed from the lights went away
        why = a.state()["why"]
        self.assertEqual([(w["logo"], w["why"]) for w in why],
                         [(True, "quiet"), (False, "sound"), (True, "quiet"), (False, "feed offline")])

    def test_new_phone_gets_an_angle_a_port_and_stream_target(self):
        reply = self.app.report(rep("a"), server_ip="192.168.8.161")
        self.assertEqual(reply["stream_to"], "192.168.8.161:9000")
        reply2 = self.app.report(rep("b"), server_ip="192.168.8.161")
        self.assertEqual(reply2["stream_to"], "192.168.8.161:9001")
        self.assertEqual(self.app.report(rep("a"), "192.168.8.161")["stream_to"], "192.168.8.161:9000")   # stable
        self.assertEqual(self.eng.defined["a"], ("phone", 9000, None))

    def test_reply_tells_the_phone_the_stream_size_and_a_lan_srt_latency(self):
        reply = self.app.report(rep("a"), "1.2.3.4")
        self.assertEqual(reply["size"], "1080p")
        self.assertEqual(reply["srt_latency_ms"], 80)

    def test_angle_defaults_to_the_phone_model_name_and_can_be_renamed(self):
        self.app.report(rep("a"), "1.2.3.4")
        self.assertEqual(self.app.state()["angles"][0]["name"], "Pixel 8a")
        self.app.set_angle("a", {"name": "Horns"})
        self.assertEqual(self.app.state()["angles"][0]["name"], "Horns")

    def test_the_hdmi_switch_survives_a_restart(self):
        # the owner, 2026-11-29: "HDMI was on again": every reboot forgot Off (hdmi_mode was saved but not in DEFAULTS, so _load dropped it)
        self.app.set_hdmi_mode("off")
        app2 = App(self.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir, now=lambda: 0)
        self.assertEqual(app2.hdmi_mode(), "off")
        self.assertEqual(app2.engine.hdmi_mode, "off")
        app3 = App(self.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir, now=lambda: 0)   # and it stays after a second restart
        self.assertEqual(app3.hdmi_mode(), "off")

    def test_every_saved_setting_is_in_the_defaults(self):
        # a key the app sets but DEFAULTS lacks is silently dropped on the next start (the HDMI switch, 2026-11-29)
        import re
        src = open(os.path.join(os.path.dirname(__file__), "..", "app.py")).read()
        used = set(re.findall(r'self\.s\["([a-z_0-9]+)"\]\s*=[^=]', src)) | set(re.findall(r'self\.s\.setdefault\("([a-z_0-9]+)"', src))
        self.assertEqual(sorted(used - set(DEFAULTS)), [])

    def test_the_audio_recorder_choice_in_the_settings_file_is_kept(self):
        """2026-12-12: "multitrack_source": "both" was written to settings.json for the ALSA comparison, but the loader kept only the keys it
        knew, so the choice vanished and the ALSA recorder never ran in a show."""
        with open(self.path, "w") as fh:
            json.dump({"multitrack_source": "both", "multitrack_device": "desk_shared"}, fh)
        app2 = App(self.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir, now=lambda: 0)
        self.assertEqual("both", app2.s["multitrack_source"])
        app2._save()
        self.assertEqual("both", json.load(open(self.path))["multitrack_source"])
        self.assertEqual("udp", self.app.s["multitrack_source"])                       # nobody asked for it: the old behaviour

    def test_settings_persist_across_restart(self):
        self.app.report(rep("a"), "1.2.3.4"); self.app.set_angle("a", {"name": "Horns", "audio_channels": [2, 3]})
        self.app.set_output("hdmi")
        app2 = App(self.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir, now=lambda: 0)
        a = app2.state()["angles"][0]
        self.assertEqual((a["name"], a["audio_channels"], app2.state()["output"]), ("Horns", [2, 3], "hdmi"))
        self.assertEqual(app2.engine.defined["a"][1], 9000)

    def test_output_is_always_on(self):
        self.assertEqual("hdmi", self.eng.output)                                   # TVs + iPad view on from the start
        self.app.set_output("neither"); self.app.s["output"] = "neither"; self.app._save()
        App(self.path, self.eng, Registry(), self.audio, assets_dir=os.path.join(self.dir, "assets"), now=lambda: self.t[0])
        self.assertEqual("hdmi", self.eng.output)                                   # an old "neither" setting is ignored

    def test_stream_wanted_only_during_a_show_and_old_phone_modes_are_ignored(self):
        self.assertFalse(self.app.report(rep("a"), "1.2.3.4")["stream"])            # show not started yet
        self.app.start_show()
        self.assertTrue(self.app.report(rep("a"), "1.2.3.4")["stream"])
        self.app.set_angle("a", {"phone_mode": "record"})                           # 0.18: no Record only / Idle any more
        self.assertTrue(self.app.report(rep("a"), "1.2.3.4")["stream"])

    # --- rig mode: logo / stream (nothing records) / record (the show) ------------------------------------------------------------
    def test_mode_is_logo_until_told_and_the_state_says_which(self):
        self.assertEqual(self.app.state()["mode"], "logo")
        self.app.set_mode("stream"); st = self.app.state()
        self.assertEqual((st["mode"], st["live"], st["show"]), ("stream", True, False))
        self.app.set_mode("record"); st = self.app.state()
        self.assertEqual((st["mode"], st["show"]), ("record", True))
        with self.assertRaises(ValueError): self.app.set_mode("party")

    def test_leaving_off_air_drops_a_pinned_backdrop_in_manual_mode_too(self):
        self._logo(); self.app.reload_assets(); self.app.set_band("The Band")
        self.app.set_control("manual")
        self.app.set_mode("stream"); self.app.report(rep("a"), "1.2.3.4")
        self.app.pick("logo")
        self.assertTrue(self.app.director.logo_pinned)
        self.app.set_mode("logo"); self.app.set_mode("stream")
        self.assertFalse(self.app.director.logo_pinned)

    def test_streaming_mode_streams_but_never_tells_a_phone_to_record_and_the_pi_does_not_record(self):
        self.app.set_mode("stream")
        r = self.app.report(rep("a", recording=False), "1.2.3.4")
        self.assertTrue(r["stream"]); self.assertFalse(r["record"]); self.assertTrue(r["live"])
        self.assertNotIn("record_start", [c[0] for c in self.eng.calls])
        self.assertNotIn("not recording", [a["text"] for a in self.app.state()["angles"][0]["phone"]["alerts"]])

    def test_logo_mode_wants_no_stream_and_the_phone_reply_says_not_live(self):
        r = self.app.report(rep("a"), "1.2.3.4")
        self.assertFalse(r["stream"]); self.assertFalse(r["live"])

    def test_recording_mode_is_the_show_and_streams_too(self):
        self.app.set_mode("record")
        r = self.app.report(rep("a"), "1.2.3.4")
        self.assertTrue(r["stream"]); self.assertTrue(r["record"])
        self.assertIn("record_start", [c[0] for c in self.eng.calls])

    def test_record_only_records_every_phone_and_streams_nothing(self):
        """2026-12-02: "Record only" is a whole-show mode: the show runs, every angle records, nothing is sent to viewers."""
        self.app.set_mode("recordonly")
        r = self.app.report(rep("a"), "1.2.3.4")
        self.assertTrue(r["record"]); self.assertFalse(r["stream"]); self.assertFalse(r["live"])
        self.assertIn("record_start", [c[0] for c in self.eng.calls])
        st = self.app.state()
        self.assertEqual((st["show"], st["live"], st["record_only"]), (True, False, True))
        self.assertEqual(st["mode"], "record")                 # phones and the old UI know three modes: this is still "the show"

    def test_record_only_ends_with_a_normal_stop_and_the_next_record_streams_again(self):
        self.app.set_mode("recordonly"); self.app.stop_show()
        self.assertEqual((self.app.state()["mode"], self.app.state()["record_only"]), ("logo", False))
        self.app.set_mode("recordonly"); self.app.set_mode("record")
        st = self.app.state()
        self.assertEqual((st["show"], st["live"], st["record_only"]), (True, True, False))

    def test_record_only_survives_a_restart(self):
        self.app.set_mode("recordonly")
        app2 = App(self.path, FakeEngine(), Registry(now=lambda: self.t[0]), FakeAudio(), assets_dir=os.path.join(self.dir, "assets"),
                   now=lambda: self.t[0], srt_base=9000)
        self.assertTrue(app2.state()["record_only"])

    def test_recording_to_streaming_stops_recording_but_keeps_streaming_and_logo_stops_both(self):
        self.app.set_mode("record"); self.app.report(rep("a"), "1.2.3.4")
        self.app.set_mode("stream")
        r = self.app.report(rep("a"), "1.2.3.4")
        self.assertTrue(r["stream"]); self.assertFalse(r["record"])
        self.assertIn("record_stop", [c[0] for c in self.eng.calls])
        self.app.set_mode("logo")
        r = self.app.report(rep("a"), "1.2.3.4")
        self.assertFalse(r["stream"]); self.assertFalse(r["record"]); self.assertFalse(self.app.state()["live"])

    def test_logo_to_recording_clears_the_stream_only_flag_so_stopping_returns_to_logo(self):
        self.app.set_mode("stream"); self.app.set_mode("record"); self.app.stop_show()
        self.assertEqual(self.app.state()["mode"], "logo")

    def test_the_mode_survives_a_restart(self):
        self.app.set_mode("stream")
        again = App(self.path, FakeEngine(), Registry(now=lambda: self.t[0]), FakeAudio(), assets_dir=os.path.join(self.dir, "assets"),
                    now=lambda: self.t[0], srt_base=9000)
        self.assertEqual(again.state()["mode"], "stream")

    def test_the_old_show_calls_still_work(self):
        self.app.start_show(); self.assertEqual(self.app.state()["mode"], "record")
        self.app.stop_show(); self.assertEqual(self.app.state()["mode"], "logo")

    def test_a_camera_can_be_put_on_air_while_streaming_only(self):
        self.app.report(rep("a"), "1.2.3.4")
        self.app.set_mode("stream"); self.app.report(rep("a"), "1.2.3.4")
        self.app.pick("a")
        self.assertEqual(self.app.state()["on_air"], "a")

    def test_while_streaming_only_a_phone_that_is_not_streaming_copies(self):
        """2026-11-24 (the owner): in Stream mode the idle phones copy; the one sending its picture waits."""
        self.app.mac = self._Mac()
        self.app.set_mode("stream")
        self.assertEqual([], self.app.report(rep("a", recording=False, streaming=True, files=self._files(1)), "1.2.3.4")["collect"])
        got = self.app.report(rep("b", recording=False, streaming=False, files=self._files(1)), "1.2.3.4")["collect"]
        self.assertEqual(1, len(got))

    def _cmds(self, pid, **kw):
        return [c["cmd"] for c in self.app.report(rep(pid, **kw), "1.2.3.4")["commands"] if c["cmd"] != "level"]

    def test_stop_show_never_deletes_anything_by_itself(self):
        self.app.set_keep_recordings(False)                  # the old auto-purge switch: it no longer deletes a thing
        self.app.start_show(); self._cmds("a")
        self.app.stop_show()
        self.assertEqual(["rec_stop"], self._cmds("a", recording=True))
        self.assertEqual([], self._cmds("a", recording=False))

    # --- storage step 3: collect is reply state, delete is a one-shot -------------------------------------------------------
    class _Mac:
        base = "http://192.168.68.5:9300"
        def ready(self): return True
        def announce(self, pid, f, token): return True

    def _files(self, *ids, **kw):
        return [{"id": i, "name": f"VS_{i}.mp4", "size": 5_000_000_000, "t": 1} for i in ids]

    def test_collect_rides_the_reply_as_state_until_the_mac_confirms(self):
        self.app.mac = self._Mac()
        self.app.report(rep("a", recording=False, files=self._files(1, 2)), "1.2.3.4")
        r1 = self.app.report(rep("a", recording=False, files=self._files(1, 2)), "1.2.3.4")
        r2 = self.app.report(rep("a", recording=False, files=self._files(1, 2)), "1.2.3.4")
        self.assertEqual(1, len(r1["collect"])); self.assertEqual(r1["collect"], r2["collect"])      # a lost reply loses nothing
        self.app.collector.verified("a", 1, "VS_1.mp4", 5_000_000_000, "f" * 64)
        self.assertEqual(2, self.app.report(rep("a", recording=False, files=self._files(1, 2)), "1.2.3.4")["collect"][0]["id"])

    def test_resuming_wakes_the_long_poll(self):
        import threading
        self.app.mac = self._Mac()
        self.app.pause_copy(True)
        self.app.report(rep("a", recording=False, files=self._files(1)), "1.2.3.4")
        out = []
        t = threading.Thread(target=lambda: out.append(self.app.poll(rep("a", recording=False, streaming=False, files=self._files(1)), "1.2.3.4", wait=5)))
        t.start(); time.sleep(0.3); self.app.pause_copy(False); t.join(3)
        self.assertEqual(1, len(out[0]["collect"]))

    def test_delete_is_a_one_shot_command_with_string_fields_for_a_verified_file(self):
        self.app.mac = self._Mac()
        self.app.report(rep("a", recording=False, files=self._files(1, 2)), "1.2.3.4")
        with self.assertRaises(ValueError): self.app.delete_files("a", [1])                 # not copied yet
        self.app.collector.verified("a", 1, "VS_1.mp4", 5_000_000_000, "f" * 64)
        self.assertEqual(1, self.app.delete_files("a", [1]))
        cmds = self.app.report(rep("a", recording=False, files=self._files(1, 2)), "1.2.3.4")["commands"]
        d = [c for c in cmds if c["cmd"] == "delete"]
        self.assertEqual([{"cmd": "delete", "id": "1", "name": "VS_1.mp4", "size": "5000000000", "force": "0"}], d)
        self.assertEqual([], [c for c in self.app.report(rep("a", recording=False), "1.2.3.4")["commands"] if c["cmd"] == "delete"])

    def test_a_filed_video_stays_on_the_phone_30_days_unless_it_is_nearly_full(self):
        day = 86400; self.t[0] = 100 * day
        old = [{"id": 1, "name": "VS_1.mp4", "size": 5_000_000_000, "t": 100 * day - 10 * day}]
        self.app.report(rep("a", recording=False, files=old), "1.2.3.4")
        self.app.collector.verified("a", 1, "VS_1.mp4", 5_000_000_000, "f" * 64, kind="pi-record")
        dels = lambda **kw: [c["id"] for c in self.app.report(rep("a", recording=False, files=old, **kw), "1.2.3.4")["commands"] if c["cmd"] == "delete"]
        self.assertEqual([], dels(free_gb=80, total_gb=100))                              # 10 days old, plenty of room: kept
        self.assertEqual(["1"], dels(free_gb=20, total_gb=100))                           # under 30% free: the oldest filed goes

    def test_delete_is_all_or_nothing(self):
        self.app.report(rep("a", recording=False, files=self._files(1, 2)), "1.2.3.4")
        self.app.collector.verified("a", 1, "VS_1.mp4", 5_000_000_000, "f" * 64, kind="pi-record")
        self.t[0] += 31 * 86400                                                           # past the 30 days they are kept
        with self.assertRaises(ValueError): self.app.delete_files("a", [1, 2])
        cmds = self.app.report(rep("a", recording=False, files=self._files(1, 2)), "1.2.3.4")["commands"]
        self.assertEqual(["1"], [c["id"] for c in cmds if c["cmd"] == "delete"])         # only the copied one (cleared by itself), never 2

    # --- storage step 7: the Pi records what it receives; phones that are not recording stream so the Pi can ------------------------
    def test_the_show_starts_and_stops_the_pi_recording_and_the_state_says_why_not(self):
        self.app.start_show()
        self.assertEqual("record_start", self.eng.calls[[c[0] for c in self.eng.calls].index("record_start")][0])
        self.assertTrue(self.app.state()["pi_record"]["on"])
        self.app.stop_show(); self.assertIn(("record_stop",), self.eng.calls)
        self.eng.rec_why = "no recording drive: the Pi is not recording"
        self.app.start_show()
        st = self.app.state()["pi_record"]; self.assertFalse(st["on"]); self.assertIn("no recording drive", st["why"])

    def test_frames_lost_before_the_recorder_show_as_a_warning_on_the_recording_card(self):
        """2026-12-01: the recorder's drops stay 0 when the Pi is too busy and the camera loses frames first; say so plainly."""
        self.app.start_show()
        self.assertEqual("", self.app.state()["pi_record"]["warn"])
        self.eng.record_status = lambda: {"recording": True, "stopped": None, "sources": {
            "usb": {"bytes": 5, "gaps": 0, "drops": 0, "state": "ok", "lost": 134, "worst_gap_s": 0.5},
            "guest-x": {"bytes": 5, "gaps": 0, "drops": 0, "state": "ok", "lost": 0, "worst_gap_s": 0.0}}}
        w = self.app.state()["pi_record"]["warn"]
        self.assertIn("134 frames", w); self.assertIn("0.5 s", w); self.assertNotIn("guest-x", w)

    def test_a_show_that_lost_camera_frames_says_so_once_in_the_show_log_when_it_stops(self):
        self.app.start_show()
        self.eng.record_status = lambda: {"recording": True, "stopped": None, "sources": {
            "usb": {"bytes": 5, "gaps": 0, "drops": 0, "state": "ok", "lost": 134, "worst_gap_s": 0.5}}}
        self.app.stop_show()
        evs = [json.loads(l) for l in open(self.app.log_path)]
        lost = [e for e in evs if e["ev"] == "pi_frames_lost"]
        self.assertEqual(1, len(lost)); self.assertIn("134 frames", lost[0]["warn"])

    def test_a_phone_that_is_not_recording_is_still_not_asked_to_stream_the_pi_does_not_record_phones(self):
        self.app.start_show()
        self.app.report(rep("a", recording=True), "1.2.3.4"); self.app.report(rep("b", recording=False), "1.2.3.4")
        self.app.set_control("manual"); self.app.pick("a")
        self.assertTrue(self.app.report(rep("a", recording=True), "1.2.3.4")["stream"])                  # on air: streams as always
        self.assertFalse(self.app.report(rep("b", recording=False, streaming=False), "1.2.3.4")["stream"])   # nobody wants its stream

    def test_a_phone_is_always_told_to_record_whatever_its_space_or_battery_and_the_pi_never_overrides_it(self):
        self.app.start_show()
        self.assertTrue(self.eng.rec_on)
        self.app.report(rep("z", recording=True), "1.2.3.4"); self.app.set_control("manual"); self.app.pick("z")
        r = self.app.report(rep("a", recording=False, streaming=False, storage_minutes_left=2, battery_pct=3, charging=False), "1.2.3.4")
        self.assertTrue(r["record"]); self.assertFalse(r["stream"])
        again = self.app.report(rep("a", recording=False, storage_minutes_left=500), "1.2.3.4")
        self.assertTrue(again["record"])
        a = next(x for x in self.app.state()["angles"] if x["id"] == "a"); self.assertNotIn("stream_only", a)

    def test_when_the_show_is_off_no_phone_is_told_to_record(self):
        self.assertFalse(self.app.report(rep("a", recording=False), "1.2.3.4")["record"])

    # --- 0.24: any helper on the network can be the destination; the Pi's drive is the default --------------------------------
    class _Target:
        def __init__(self, base, label="", kind="", ready=True, free=100.0):
            self.base, self._label, self._kind, self._ready, self.free, self.told = base, label, kind, ready, free, []
        label = property(lambda s: s._label); kind = property(lambda s: s._kind)
        def ready(self): return self._ready
        def url_for(self, host=""):
            from vsapp.maclink import MacLink
            return MacLink.url_for(self, host)
        def reachable(self): return True
        def stop(self): pass
        def announce(self, pid, f, token): self.told.append(pid); return True
        def public(self): return {"url": self.base, "ready": self._ready, "reachable": True, "free_gb": self.free, "busy": False, "active": [], "dest": "", "label": self._label, "kind": self._kind}

    def _two_targets(self):
        pi = self._Target("http://127.0.0.1:9300", "Pi 2TB drive", "pi-drive"); mac = self._Target("http://192.168.68.5:9300", "Mac", "mac")
        self.app.targets["pi"], self.app.targets["mac"] = pi, mac
        self.app.use_target("pi")
        return pi, mac

    def test_the_first_configured_target_is_the_default_and_state_lists_them_all(self):
        pi, mac = self._two_targets()
        tl = {t["id"]: t for t in self.app.state()["targets"]}
        self.assertEqual({"pi", "mac"}, set(tl)); self.assertTrue(tl["pi"]["active"]); self.assertFalse(tl["mac"]["active"])
        self.assertEqual(("Pi 2TB drive", "pi-drive", True), (tl["pi"]["name"], tl["pi"]["kind"], tl["pi"]["ready"]))
        self.assertEqual("pi", self.app.state()["target"])

    def test_the_pi_sd_card_target_carries_a_warning(self):
        self.app.targets["sd"] = self._Target("http://127.0.0.1:9301", "Pi SD card", "pi-sd")
        self.assertIn("tests only", [t for t in self.app.state()["targets"] if t["id"] == "sd"][0]["warn"])

    def test_switching_target_sends_files_to_the_new_helper_and_resets_the_running_upload(self):
        pi, mac = self._two_targets()
        self.app.report(rep("a", recording=False, streaming=False, files=self._files(1, 2)), "1.2.3.4"); self.app.collect("a")
        r1 = self.app.report(rep("a", recording=False, streaming=False, files=self._files(1, 2)), "1.2.3.4")["collect"]
        self.assertTrue(r1[0]["url"].startswith("http://1.2.3.4:9300/"))                    # the Pi's own helper: reached on the Pi's address
        self.app.use_target("mac")
        r2 = self.app.report(rep("a", recording=False, streaming=False, files=self._files(1, 2)), "1.2.3.4")["collect"]
        self.assertTrue(r2[0]["url"].startswith("http://192.168.68.5:9300/"))
        self.assertEqual(1, len(mac.told)); self.assertEqual("mac", self.app.state()["target"])

    def test_the_chosen_target_survives_a_restart_and_an_unknown_one_is_refused(self):
        self._two_targets(); self.app.use_target("mac")
        with self.assertRaises(ValueError): self.app.use_target("nope")
        again = App(self.path, FakeEngine(), Registry(now=lambda: self.t[0]), FakeAudio(), assets_dir=self.dir, now=lambda: self.t[0], srt_base=9000)
        again.targets["pi"] = self._Target("http://127.0.0.1:9300", "Pi", "pi-drive"); again.targets["mac"] = self._Target("http://192.168.68.5:9300", "Mac", "mac")
        again.pick_target()
        self.assertEqual("mac", again.state()["target"])

    def test_no_ready_target_leaves_the_files_on_the_phone_with_a_plain_reason(self):
        self.app.targets["pi"] = self._Target("http://127.0.0.1:9300", "Pi 2TB drive", "pi-drive", ready=False); self.app.use_target("pi")
        self.app.report(rep("a", recording=False, streaming=False, files=self._files(1)), "1.2.3.4")
        self.assertEqual([], self.app.report(rep("a", recording=False, streaming=False, files=self._files(1)), "1.2.3.4")["collect"])
        self.assertIn("not ready", self._view()["blocked"])

    # --- storage step 6: what the Files sheet and the Show over checklist show ------------------------------------------------
    def _view(self, pid="a"):
        return next(x for x in self.app.files_view(fresh=True)["phones"] if x["id"] == pid)

    def test_files_view_says_where_each_file_is_and_why_a_phone_is_stuck(self):
        self.app.report(rep("a", recording=False, streaming=False, files=self._files(1, 2, 3)), "1.2.3.4")
        v = self._view()
        self.assertEqual(["queued"] * 3, [f["state"] for f in v["files"]])                  # queued by themselves
        self.assertIn("Mac", v["blocked"])                                                   # no helper known
        self.app.mac = self._Mac()
        v = self._view(); self.assertEqual("", v["blocked"])
        self.assertEqual(["queued"] * 3, [f["state"] for f in v["files"]])
        self.app.report(rep("a", recording=False, streaming=False, files=self._files(1, 2, 3)), "1.2.3.4")
        self.assertEqual(["copying", "queued", "queued"], [f["state"] for f in sorted(self._view()["files"], key=lambda f: f["id"])])
        self.app.collector.verified("a", 1, "VS_1.mp4", 5_000_000_000, "f" * 64)
        self.assertEqual("safe", next(f for f in self._view()["files"] if f["id"] == 1)["state"])
        self.assertEqual((2, 10.0), (self.app.files_view(fresh=True)["unsafe_files"], self.app.files_view(fresh=True)["unsafe_gb"]))

    def test_files_view_fast_skips_the_scan_and_says_sets_are_still_loading_then_reuses_the_last_scan(self):
        calls = []
        real = self.app.shows_view
        self.app.shows_view = lambda *a, **k: calls.append(1) or real(*a, **k)
        j = self.app.files_view(fast=True)
        self.assertEqual(([], True, 0), (j["shows"], j["shows_pending"], len(calls)))          # nothing scanned yet: empty, flagged
        self.app.files_view(fresh=True)                                                                # the full look scans once
        j = self.app.files_view(fast=True)
        self.assertEqual((False, 1), (j["shows_pending"], len(calls)))                       # the fast look reuses it and does not scan

    def test_files_view_says_how_many_guest_videos_came_in_for_this_show(self):
        self.assertEqual({"count": 0, "show": None}, self.app.files_view(fresh=True)["guest_videos"])         # no drive, no show: quietly nothing
        class U:
            def count(self, tag): return 3 if tag else 0
        self.app.uploads = U(); self.app.start_show()
        g = self.app.files_view(fresh=True)["guest_videos"]; self.assertEqual(3, g["count"]); self.assertEqual(self.app.show_tag(), g["show"])

    def test_files_view_carries_speed_and_time_left_once_bytes_are_moving(self):
        self.app.mac = self._Mac()
        up = lambda sent: [{"id": 1, "name": "VS_1.mp4", "sent": sent, "size": 5_000_000_000, "state": "sending"}]
        self.app.report(rep("a", recording=False, streaming=False, files=self._files(1, 2), uploads=up(0)), "1.2.3.4")
        self.app.collect("a")
        self.app.report(rep("a", recording=False, streaming=False, files=self._files(1, 2), uploads=up(0)), "1.2.3.4")
        v = self._view(); self.assertIsNone(v["speed_bps"]); self.assertIsNone(v["eta_s"])
        self.t[0] += 10
        self.app.report(rep("a", recording=False, streaming=False, files=self._files(1, 2), uploads=up(100_000_000)), "1.2.3.4")
        v = self._view()
        self.assertAlmostEqual(10_000_000, v["speed_bps"], delta=1)
        self.assertEqual(round((4_900_000_000 + 5_000_000_000) / 10_000_000), round(v["eta_s"]))

    def test_blocked_reasons(self):
        self.app.mac = self._Mac()
        self.app.report(rep("a", recording=False, streaming=False, battery_pct=12, charging=False, files=self._files(1)), "1.2.3.4")
        self.assertEqual("", self._view()["blocked"])                                       # no battery gate: it sends, resumable, until 1%
        self.app.report(rep("a", recording=False, streaming=False, battery_pct=90, thermal=3, files=self._files(1)), "1.2.3.4")
        self.assertIn("hot", self._view()["blocked"])
        self.app.report(rep("a", recording=False, streaming=False, battery_pct=90, files=self._files(1), app="0.20"), "1.2.3.4")
        self.assertIn("0.21", self._view()["blocked"])

    def test_a_file_still_being_written_is_not_collectable_and_not_safe(self):
        self.app.report(rep("a", recording=True, files=[{"id": 1, "name": "VS_1.mp4", "size": 9, "t": 1, "pending": True}]), "1.2.3.4")
        self.assertEqual("pending", self._view()["files"][0]["state"])

    def test_after_the_show_a_phone_copies_by_itself_once_its_file_is_closed(self):
        self.app.mac = self._Mac()
        self.app.start_show(); self.app.report(rep("a", recording=True, files=self._files(1)), "1.2.3.4")
        self.assertEqual([], self.app.report(rep("a", recording=True, files=self._files(1)), "1.2.3.4")["collect"])    # never mid-show
        self.app.stop_show()
        pending = [dict(x, pending=True) for x in self._files(1)]
        self.assertEqual([], self.app.report(rep("a", recording=True, files=pending), "1.2.3.4")["collect"])         # still closing its file
        got = self.app.report(rep("a", recording=False, streaming=False, files=self._files(1)), "1.2.3.4")["collect"]
        self.assertEqual(1, len(got))

    def test_settings_are_synced_to_the_disk_so_a_power_cut_cannot_leave_them_empty(self):
        from unittest import mock
        import vsswitch.durable as durable
        with mock.patch.object(durable.os, "fsync", wraps=os.fsync) as fs:
            self.app.set_keep_recordings(True)
        self.assertGreaterEqual(fs.call_count, 2)                         # the file, then its folder
        self.assertTrue(json.load(open(self.path))["keep_recordings"])

    def test_a_phone_too_hot_to_upload_lets_another_copy(self):
        """2026-11-24: the 8a at heat 3 (charging) could not upload but held the only slot."""
        self.app.mac = self._Mac()
        self.assertEqual([], self.app.report(rep("hot", recording=False, thermal=3, files=self._files(1)), "1.2.3.4")["collect"])
        self.assertEqual(1, len(self.app.report(rep("cool", recording=False, thermal=0, files=self._files(1)), "1.2.3.4")["collect"]))

    def test_collecting_runs_by_itself(self):
        """2026-11-24 (the owner): turn the rig on and everything moves; this replaces the 21 Nov 'never automatic' rule."""
        self.app.mac = self._Mac()
        got = self.app.report(rep("a", recording=False, streaming=False, files=self._files(1)), "1.2.3.4")["collect"]
        self.assertEqual(1, len(got))

    def test_a_copied_file_is_cleared_off_the_phone_by_itself_but_never_during_a_show(self):
        self.app.mac = self._Mac()
        self.app.report(rep("a", recording=False, files=self._files(1, 2)), "1.2.3.4")
        self.app.collector.verified("a", 1, "VS_1.mp4", 5_000_000_000, "f" * 64, kind="pi-record")
        self.app.start_show()
        self.assertNotIn("delete", self._cmds("a", recording=True, files=self._files(1, 2)))
        self.app.stop_show()
        self.t[0] += 31 * 86400
        cmds = self.app.report(rep("a", recording=False, files=self._files(1, 2)), "1.2.3.4")["commands"]
        dels = [c for c in cmds if c["cmd"] == "delete"]
        self.assertEqual([("1", "0")], [(c["id"], c["force"]) for c in dels])        # only the verified one, never forced
        again = self.app.report(rep("a", recording=False, files=self._files(1, 2)), "1.2.3.4")["commands"]
        self.assertEqual([], [c for c in again if c["cmd"] == "delete"])            # asked once, not on every report

    def test_pause_stops_every_copy_until_resume_and_survives_a_restart(self):
        self.app.mac = self._Mac()
        self.assertEqual(1, len(self.app.report(rep("a", recording=False, files=self._files(1, 2)), "1.2.3.4")["collect"]))
        self.app.pause_copy(True)
        self.assertEqual([], self.app.report(rep("a", recording=False, files=self._files(1, 2)), "1.2.3.4")["collect"])
        self.assertTrue(self.app.state()["copy_paused"])
        again = App(self.path, FakeEngine(), Registry(now=lambda: self.t[0]), FakeAudio(), assets_dir=os.path.join(self.dir, "assets"),
                    now=lambda: self.t[0], srt_base=9000)
        self.assertTrue(again.collector.paused)
        self.app.pause_copy(False)
        self.assertEqual(1, len(self.app.report(rep("a", recording=False, files=self._files(1, 2)), "1.2.3.4")["collect"]))

    # --- the 32-channel multitrack follows the show -------------------------------------------------------------------------------
    class _MT:
        def __init__(self): self.calls = []; self.why = ""
        def start(self, folder): self.calls.append(("start", folder)); return self.why
        def stop(self): self.calls.append(("stop",))
        def status(self): return {"running": bool(self.calls and self.calls[-1][0] == "start" and not self.why), "channels": 22}

    def test_the_multitrack_starts_and_stops_with_the_show_inside_the_shows_folder(self):
        root = tempfile.mkdtemp()
        self.app.engine.recorder = type("R", (), {"root": root, "dir": os.path.join(root, "20261121-200000"), "show": "20261121-200000"})()
        mt = self._MT(); self.app.multitrack = mt
        self.app.start_show()
        self.assertEqual("start", mt.calls[0][0])
        self.assertEqual(os.path.join(root, "20261121-200000", "20261121-200000 Audio"), mt.calls[0][1])
        self.assertTrue(mt.calls[0][1].startswith(root) and mt.calls[0][1].endswith(" Audio"))
        self.assertTrue(self.app.state()["pi_record"]["multitrack"]["running"])
        self.app.stop_show()
        self.assertEqual(("stop",), mt.calls[-1])

    def _aux_show(self, mixer_files):
        import array
        from vsapp.showaudio import Relay, packet, RATE
        root = tempfile.mkdtemp(); show = "20261121-200000"
        self.app.engine.recorder = type("R", (), {"root": root, "dir": os.path.join(root, show), "show": show})()
        self.app.engine.show_audio = Relay(agc=False)
        mt = self._MT(); self.app.multitrack = mt
        self.app.start_show()
        adir = os.path.join(root, show, f"{show} Audio")
        self.assertIsNotNone(self.app.engine.show_audio.aux_tap)
        self.app.engine.show_audio.feed(packet(0, RATE, 2, 2, array.array("h", [900, -900] * (RATE * 2)).tobytes()))   # 2 s of sound arrives
        for n in mixer_files:
            open(os.path.join(adir, n), "wb").write(b"x" * 100)
        self.app.stop_show()
        return adir

    def test_with_no_mixer_show_mix_the_pi_keeps_the_aux_sound_for_the_cameras(self):
        adir = self._aux_show([])
        self.assertEqual(["aux-L.wav", "aux-R.wav"], sorted(os.listdir(adir)))
        self.assertIsNone(self.app.engine.show_audio.aux_tap)

    def test_with_the_mixers_show_mix_recorded_the_aux_stand_in_is_thrown_away(self):
        adir = self._aux_show(["Ch07.wav", "Ch08.wav"])
        self.assertEqual(["Ch07.wav", "Ch08.wav"], sorted(os.listdir(adir)))

    def test_a_warning_when_no_sound_reaches_the_pi_so_the_camera_files_would_be_silent(self):
        from vsapp.showaudio import Relay
        root = tempfile.mkdtemp(); show = "20261121-200000"
        self.app.engine.recorder = type("R", (), {"root": root, "dir": os.path.join(root, show), "show": show})()
        self.app.engine.show_audio = Relay(agc=False); self.app.multitrack = self._MT()
        self.app.start_show()
        self.assertEqual("", self.app._sound_warning(True))                       # just started: give it time
        tap = self.app.engine.show_audio.aux_tap
        tap.t0 -= 30
        self.assertIn("No sound is reaching the Pi", self.app._sound_warning(True))
        self.assertEqual("", self.app._sound_warning(False))
        tap.heard = 48000
        self.assertEqual("", self.app._sound_warning(True))                       # the aux sound is arriving
        self.app.stop_show()

    def test_the_show_says_which_computer_started_it_and_a_second_start_changes_nothing(self):
        self.app.start_show("192.168.8.207")
        self.assertEqual("192.168.8.207", self.app.state()["show_by"])
        t0 = self.app._show_t0
        self.app.start_show("192.168.8.50")                                       # a second controller pressing Start: refused, nothing changes
        self.assertEqual("192.168.8.207", self.app.state()["show_by"]); self.assertEqual(t0, self.app._show_t0)
        self.app.stop_show()
        self.assertEqual("", self.app.state()["show_by"])

    def test_the_aux_dongles_normal_lumps_are_not_logged_and_a_real_pause_is_logged_once_in_a_while(self):
        """2026-12-20: ~4 'feed paused ~270 ms' lines a second, each starting vcgencmd and dmesg, on a Pi short of CPU."""
        import threading
        started = []
        orig = threading.Thread
        class T:
            def __init__(self, target=None, **kw): self.t = target
            def start(self): started.append(self.t)
        threading.Thread = T
        self.addCleanup(setattr, threading, "Thread", orig)
        for _ in range(50):
            self.app.sound_pause({"kind": "sender", "gap_ms": 280})                  # a lump: ignored
        self.assertEqual([], started)
        self.app.sound_pause({"kind": "sender", "gap_ms": 1500})                     # a real pause: logged
        self.app.sound_pause({"kind": "sender", "gap_ms": 1600})                     # right after: counted, not logged
        self.assertEqual(1, len(started)); self.assertEqual(1, self.app._sound_pause_skipped)
        self.app._sound_pause_at -= 10
        self.app.sound_pause({"kind": "listener", "gap_ms": 900})
        self.assertEqual(2, len(started))

    def test_the_recorder_is_told_to_skip_the_mixers_own_mixes(self):
        # 2026-12-11 (the owner): channels 1-10 are mixes used in the programs, not recorded; 11 and up are the inputs
        root = tempfile.mkdtemp()
        self.app.engine.recorder = type("R", (), {"root": root, "dir": os.path.join(root, "20261121-200000"), "show": "20261121-200000"})()
        mt = self._MT(); self.app.multitrack = mt
        self.app.start_show()
        self.assertEqual(11, mt.first_channel)
        self.app.stop_show()
        self.app.s["multitrack_first_channel"] = 1                  # a setting, for a rig that wants everything
        self.app.start_show()
        self.assertEqual(1, mt.first_channel)

    def test_the_usb_cameras_are_held_back_from_the_recording_until_they_have_their_4k_size(self):
        # 2026-12-11: the first frames of a 4K recording were 1080p (the old reader was heard until it was replaced)
        order = []
        eng = self.app.engine
        eng.hold_usb_taps = lambda: order.append("hold")
        eng.release_usb_taps = lambda: order.append("release")
        real_rs, real_define = eng.record_start, eng.define
        eng.record_start = lambda sid: order.append("record_start") or real_rs(sid)
        eng.define = lambda *a, **k: order.append("define") or real_define(*a, **k)
        self.app.start_show()
        self.assertEqual("hold", order[0])
        self.assertLess(order.index("hold"), order.index("record_start"))
        self.assertEqual("release", order[-1])
        if "define" in order:
            self.assertLess(order.index("define"), order.index("release"))

    def test_the_recording_is_closed_before_the_usb_cameras_go_back_to_1080p(self):
        # 2026-12-11: the last frames of a 4K recording were 1080p (the cameras switched back while the file was still open)
        self.app.start_show()
        order = []
        eng = self.app.engine
        eng.hold_usb_taps = lambda: order.append("hold")
        eng.release_usb_taps = lambda: order.append("release")
        real_stop, real_define = eng.record_stop, eng.define
        eng.record_stop = lambda: order.append("record_stop") or real_stop()
        eng.define = lambda *a, **k: order.append("define") or real_define(*a, **k)
        self.app.stop_show()
        self.assertEqual("hold", order[0])
        self.assertLess(order.index("hold"), order.index("record_stop"))
        self.assertLess(order.index("record_stop"), order.index("release"))
        if "define" in order:
            self.assertGreater(order.index("define"), order.index("hold"))

    def test_a_service_stop_during_a_show_finishes_the_recordings_first(self):
        # 2026-11-29: SIGTERM mid-show left the 32 mixer channels as .wav.part for good
        mt = self._MT(); self.app.multitrack = mt
        stopped = []; self.app.engine.record_stop = lambda: stopped.append(True)
        self.app.finish_recordings()
        self.assertEqual(("stop",), mt.calls[-1]); self.assertEqual([True], stopped)

    def test_finishing_recordings_works_with_no_multitrack_and_survives_a_hung_one(self):
        self.app.multitrack = None
        self.app.finish_recordings()
        class Bad(self._MT):
            def stop(self): raise OSError("drive gone")
        self.app.multitrack = Bad(); self.app.finish_recordings()                 # must not stop the rest of the shutdown

    def show_log(self):
        out = []
        for line in open(self.app.log_path):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
        return out

    def test_stop_show_with_a_guest_connected_still_stops_the_pi_recording_and_the_desk_channels(self):
        """2026-11-29: dict(cameras, **angles, **guest_names) raised 'multiple values for keyword argument' whenever a guest was in. The show flag
        was already off by then, so the log line, the phones' stop and BOTH recorders never ran: 56 minutes of audio and 26 of guest video for a 2 minute show."""
        mt = self._MT(); self.app.multitrack = mt
        self.app.report(guest("guest-ab12"), "1.2.3.4")
        self.app.start_show()
        self.app.stop_show()
        self.assertIn(("record_stop",), self.eng.calls)
        self.assertEqual(("stop",), mt.calls[-1])
        self.assertFalse(self.app.s["show"])
        self.assertTrue([e for e in self.show_log() if e.get("ev") == "show" and e.get("on") is False])
        self.assertIn("guest-ab12", list(self.app.s["sets"].values())[-1]["cameras"])

    def test_a_stop_that_died_halfway_is_finished_by_going_to_streaming_or_off_air(self):
        # your second tap: the flag was already off, so set_mode skipped stop_show and the recorders ran on
        for mode in ("stream", "logo"):
            mt = self._MT(); self.app.multitrack = mt; self.eng.calls.clear()
            self.eng.rec_on = True
            self.app.s["show"] = False
            self.app.s["live"] = (mode == "logo")                      # so the mode really changes
            self.app.set_mode(mode)
            self.assertIn(("record_stop",), self.eng.calls, mode)
            self.assertEqual(("stop",), mt.calls[-1], mode)

    def test_a_recorder_running_with_no_show_is_stopped_after_a_few_seconds(self):
        mt = self._MT(); self.app.multitrack = mt
        self.eng.rec_on = True
        self.app.watch_recorders()
        self.assertNotIn(("record_stop",), self.eng.calls)            # seen once: a stop may be in progress
        self.t[0] += 9; self.app.watch_recorders()
        self.assertIn(("record_stop",), self.eng.calls)
        self.assertTrue([e for e in self.show_log() if e.get("ev") == "recorders_stopped"])

    def test_the_watchdog_leaves_a_real_show_alone(self):
        self.app.start_show(); self.eng.calls.clear()
        for _ in range(5):
            self.t[0] += 600; self.app.watch_recorders()
        self.assertNotIn(("record_stop",), self.eng.calls)

    def test_starting_a_show_that_is_already_on_does_nothing(self):
        # 2026-11-29: a second Record while the first show was on began a second show and a second audio folder
        self.app.start_show(); first = self.app.s["show_started"]
        self.t[0] += 700; self.eng.calls.clear()
        self.app.start_show()
        self.assertEqual(first, self.app.s["show_started"]); self.assertEqual([], [c for c in self.eng.calls if c[0] == "record_start"])

    def test_the_trash_sits_beside_the_shows_folder_on_the_recording_drive_and_nowhere_when_there_is_no_drive(self):
        self.assertEqual("", self.app._trash_dir())
        root = os.path.join(tempfile.mkdtemp(), "video_streamer", "guests")
        self.app.engine.recorder = type("R", (), {"root": root})()
        self.assertEqual(os.path.join(os.path.dirname(root), ".trash"), self.app._trash_dir())
        other = tempfile.mkdtemp(); self.app.engine.recorder = type("R", (), {"root": other})()
        self.assertEqual(os.path.join(other, ".trash"), self.app._trash_dir())           # a root that is not "guests": inside it, hidden from the shows list

    def test_a_dead_channel_the_recorder_throws_away_is_moved_by_the_apps_trash_and_labelled_with_the_show(self):
        base = tempfile.mkdtemp(); root = os.path.join(base, "video_streamer", "guests"); os.makedirs(os.path.join(root, "s1", "s1 Audio"))
        f = os.path.join(root, "s1", "s1 Audio", "Ch02.wav"); open(f, "wb").write(b"x")
        self.app.engine.recorder = type("R", (), {"root": root, "dir": os.path.join(root, "s1"), "show": "s1"})()
        self.assertTrue(self.app.trash_put([f], "dead channel"))
        self.assertFalse(os.path.exists(f))
        [e] = self.app.trash.entries(); self.assertEqual(("dead channel", "s1"), (e["reason"], e["show"]))
        self.assertEqual([], self.app._shows_on_drive() and [n for n in self.app._shows_on_drive() if n.startswith(".")])

    def test_the_desks_channel_names_are_read_and_the_last_good_ones_kept(self):
        # 2026-11-25: a set's WAVs say "11 KICK.wav"; a mixer that can't be reached keeps the names read before
        self.app.desk_names = lambda: {1: "KICK", 2: "SNARE"}
        self.assertTrue(self.app.refresh_desk_names())
        self.assertEqual({"11": "KICK", "12": "SNARE"}, self.app.s["desk_names"])
        self.app.desk_names = lambda: None
        self.assertFalse(self.app.refresh_desk_names())
        self.assertEqual({"11": "KICK", "12": "SNARE"}, self.app.s["desk_names"])

    def test_record_and_stop_read_the_desk_names_only_with_the_multitrack_on(self):
        calls = []
        self.app.desk_names = lambda: calls.append(1) or {3: "TOM"}
        self.app.start_show(); self.app.stop_show()
        self.assertEqual([], calls)                                   # no multitrack: nothing to name
        root = tempfile.mkdtemp()
        self.app.engine.recorder = type("R", (), {"root": root, "dir": os.path.join(root, "s"), "show": "s"})()
        self.app.multitrack = self._MT()
        self.app.start_show(); self.app.stop_show()
        for th in list(self.app._desk_threads):
            th.join(5)
        self.assertEqual(2, len(calls)); self.assertEqual({"13": "TOM"}, self.app.s["desk_names"])

    def test_a_multitrack_that_cannot_start_is_said_plainly_and_the_show_goes_on(self):
        root = tempfile.mkdtemp()
        self.app.engine.recorder = type("R", (), {"root": root, "dir": os.path.join(root, "show"), "show": "show"})()
        mt = self._MT(); mt.why = "no space on the drive"; self.app.multitrack = mt
        self.app.start_show()
        self.assertTrue(self.app.state()["show"])
        self.assertIn("no space", self.app.state()["pi_record"]["multitrack_why"])

    # --- sending a recorded show from the Pi's recording drive to the Mac (by hand) -------------------------------------------
    def _send_setup(self):
        import sys
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
        import mac_helper as mh
        root = tempfile.mkdtemp()
        self.rec_root = os.path.join(root, "rec"); show = os.path.join(self.rec_root, "show1"); os.makedirs(show)
        open(os.path.join(show, "Front.ts"), "wb").write(b"x" * 100000)
        self.app.engine.recorder = type("R", (), {"root": self.rec_root})()
        h = mh.Helper(os.path.join(root, "dest"), os.path.join(root, "state"), floor_gb=0.0, archive=True)
        srv = mh.serve(h, 0, "127.0.0.1"); self.addCleanup(srv.shutdown)
        self.app.targets["mac"] = type("M", (), {"base": "http://127.0.0.1:%d" % srv.server_address[1], "key": h.key, "ready": lambda s: True,
                                                 "label": "Mac"})()
        self.helper = h
        return show

    def _wait_send(self):
        for _ in range(100):
            if not self.app.state()["sending"]["running"]:
                break
            time.sleep(0.1)

    def test_sending_a_show_is_manual_and_reports_what_arrived(self):
        show = self._send_setup()
        self.assertTrue(self.app.state()["sending"]["can"])
        self.assertEqual("show1", self.app.state()["sending"]["last_show"])
        self.app.send_show("")
        self._wait_send()
        v = self.app.state()["sending"]
        self.assertFalse(v["running"]); self.assertEqual([], v["failed"]); self.assertGreaterEqual(len(v["verified"]), 2)
        self.assertTrue(os.path.exists(os.path.join(show, "Front.ts")))             # nothing deleted unless asked

    def test_sending_can_clear_the_pis_copy_but_only_for_verified_files(self):
        show = self._send_setup()
        self.app.send_show("show1", delete_after=True); self._wait_send()
        self.assertFalse(os.path.exists(os.path.join(show, "Front.ts")))

    def test_sending_only_ever_goes_to_the_mac_never_to_a_helper_on_the_pi(self):
        self._send_setup()
        mac = self.app.targets.pop("mac")
        self.app.targets["pirecord"] = mac; self.app.mac = mac                      # the active destination is the Pi's own drive
        with self.assertRaises(ValueError): self.app.send_show("show1", delete_after=True)
        self.assertTrue(os.path.exists(os.path.join(self.rec_root, "show1", "Front.ts")))

    def test_clearing_the_pis_copy_needs_the_mac_to_hold_the_bytes_now_not_an_old_receipt(self):
        import shutil
        show = self._send_setup()
        self.app.send_show("show1"); self._wait_send()                             # first a plain send: the helper keeps a receipt
        for n in os.listdir(self.helper.dest):                                     # the Mac's copies were moved away or deleted
            if not n.startswith("."):
                shutil.rmtree(os.path.join(self.helper.dest, n))
        self.app.send_show("show1", delete_after=True); self._wait_send()
        self.assertFalse(os.path.exists(os.path.join(show, "Front.ts")))
        landed = [f for _, _, fs in os.walk(self.helper.dest) for f in fs]
        self.assertTrue(any(f.endswith("Front.ts") for f in landed))               # it really is on the Mac again before the Pi let go

    # --- 2026-11-24: the Pi sends to the Mac by itself ------------------------------------------------------------------------
    def _auto_setup(self, archive=True):
        show = self._send_setup()
        os.rename(show, os.path.join(self.rec_root, "20261124-212149")); show = os.path.join(self.rec_root, "20261124-212149")
        ph = os.path.join(os.path.dirname(self.rec_root), "phones", "pixel-8a"); os.makedirs(ph)
        self.vid = os.path.join(ph, "VS_20261124_212152.mp4"); open(self.vid, "wb").write(b"v" * 50000)
        self.helper.archive = archive
        self.app.targets["mac"].info = {"archive": archive}
        return show

    def _landed(self):
        return {f for _, _, fs in os.walk(self.helper.dest) for f in fs}

    def test_a_finished_show_and_its_phone_files_go_to_the_mac_by_themselves(self):
        show = self._auto_setup()
        self.assertTrue(self.app.auto_send_tick()); self._wait_send()
        landed = self._landed()
        self.assertTrue(any(f.endswith("Front.ts") for f in landed)); self.assertTrue(any("VS_20261124_212152" in f for f in landed))
        self.assertFalse(os.path.exists(self.vid)); self.assertFalse(os.path.exists(os.path.join(show, "Front.ts")))   # on the 2TB: cleared here
        self.assertFalse(self.app.auto_send_tick())                                 # nothing left to do

    def test_on_a_macs_own_disk_the_pi_keeps_its_copy_and_does_not_send_it_twice(self):
        show = self._auto_setup(archive=False)
        self.assertTrue(self.app.auto_send_tick()); self._wait_send()
        self.assertTrue(os.path.exists(self.vid)); self.assertTrue(os.path.exists(os.path.join(show, "Front.ts")))
        self.assertFalse(self.app.auto_send_tick())                                 # remembered as sent

    def test_sent_to_the_macs_disk_it_goes_again_once_the_2tb_is_there_and_only_then_is_cleared(self):
        show = self._auto_setup(archive=False)
        self.assertTrue(self.app.auto_send_tick()); self._wait_send()
        self.assertTrue(os.path.exists(self.vid))
        self.helper.archive = True; self.app.targets["mac"].info = {"archive": True}       # the 2TB was plugged into the Mac
        self.assertTrue(self.app.auto_send_tick()); self._wait_send()
        self.assertFalse(os.path.exists(self.vid)); self.assertFalse(os.path.exists(os.path.join(show, "Front.ts")))

    def test_nothing_goes_to_the_mac_until_start_syncing_is_pressed(self):
        self._auto_setup()
        self.app.s["sync_until"] = None
        self.assertFalse(self.app.auto_send_tick())
        self.app.sync(all=True)
        self.assertTrue(self.app.auto_send_tick()); self._wait_send()
        self.assertTrue(any("VS_20261124_212152" in f for f in self._landed()))

    def test_prioritize_sends_just_that_set_and_leaves_the_others(self):
        show = self._auto_setup()
        newer = os.path.join(self.rec_root, "20261125-212149"); os.makedirs(newer)
        open(os.path.join(newer, "Front.ts"), "wb").write(b"z" * 5000)
        self.app.s["sync_until"] = None
        self.app.sync(first="20261125-212149")
        self.assertTrue(self.app.auto_send_tick()); self._wait_send()
        self.assertTrue(os.path.exists(os.path.join(show, "Front.ts")))             # the older set still waits
        self.assertFalse(os.path.exists(os.path.join(newer, "Front.ts")))           # the prioritized one went
        self.assertFalse(self.app.auto_send_tick())

    # --- 2026-12-13: a show under 10 seconds is an accident (like an undo): deleted for good right after Stop (the owner said yes to this) --------
    SHORT_SET = "20261124-212149"

    def _short_setup(self, seconds):
        """The show folder of SHORT_SET holds a camera file and a mix channel that really are `seconds` long."""
        import wave
        show = self._auto_setup()
        adir = os.path.join(show, self.SHORT_SET + " Audio"); os.makedirs(adir, exist_ok=True)
        with wave.open(os.path.join(adir, "Ch07.wav"), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000); w.writeframes(b"\0\0" * int(8000 * seconds))
        self.app.probe_len = lambda path: float(seconds)                              # the camera file is as long as the audio
        return show

    def _stop_and_look(self, show_dir=None):
        """What stop_show does at the end, for the show filed as SHORT_SET (the recorders are closed by then)."""
        self.app._show_t0 = autosend_start(self.SHORT_SET); self.app._show_t1 = self.app._show_t0 + 5
        self.app._drop_short_show(self.SHORT_SET)

    def _logged(self, ev):
        out = []
        try:
            for line in open(self.app.log_path):
                j = json.loads(line)
                if j.get("ev") == ev:
                    out.append(j)
        except OSError:
            pass
        return out

    def test_a_show_whose_recording_is_nine_seconds_is_deleted_for_good_and_the_log_says_why(self):
        show = self._short_setup(9)
        self._stop_and_look()
        self.assertFalse(os.path.exists(show))                                           # the folder and everything in it
        self.assertTrue(os.path.exists(self.vid))                                        # a phone's own file is not part of this
        line = self._logged("short_show_deleted")
        self.assertEqual(1, len(line))
        self.assertEqual(self.SHORT_SET, line[0]["show"]); self.assertAlmostEqual(9.0, line[0]["seconds"], delta=0.1)
        self.assertEqual(10, line[0]["limit"]); self.assertIn("files", line[0]); self.assertIn("why", line[0])
        self.assertNotIn(self.SHORT_SET, (self.app.s.get("sets") or {}))

    def test_ten_and_eleven_seconds_are_real_shows_and_are_never_touched(self):
        for secs in (10, 11, 120):
            show = self._short_setup(secs)
            self._stop_and_look()
            self.assertTrue(os.path.exists(os.path.join(show, "Front.ts")), secs)
        self.assertEqual([], self._logged("short_show_deleted"))

    def test_a_show_with_a_file_already_sent_to_the_mac_or_2tb_is_kept(self):
        show = self._short_setup(4)
        with open(self.app._sent_path(), "w") as fh:
            json.dump({self.SHORT_SET: {"Front.ts": [5000, 1.0, True, "2TB"]}}, fh)
        self._stop_and_look()
        self.assertTrue(os.path.exists(os.path.join(show, "Front.ts")))
        self.assertIn("already sent", self._logged("short_show_kept")[0]["why"])

    def test_a_show_that_is_being_sent_or_has_an_unfinished_file_is_kept(self):
        show = self._short_setup(4)
        self.app._send = {"running": True, "show": self.SHORT_SET}
        self._stop_and_look()
        self.assertTrue(os.path.exists(os.path.join(show, "Front.ts")))
        self.app._send = {"running": False, "show": ""}
        open(os.path.join(show, "Ch01.wav.part"), "wb").write(b"x")
        self._stop_and_look()
        self.assertTrue(os.path.exists(os.path.join(show, "Front.ts")))

    def test_a_length_that_cannot_be_measured_from_the_recording_keeps_the_show(self):
        show = self._short_setup(4)
        self.app.probe_len = lambda path: None                                           # a camera file that cannot be read
        self._stop_and_look()
        self.assertTrue(os.path.exists(os.path.join(show, "Front.ts")))
        empty = os.path.join(self.rec_root, "20260101-000000"); os.makedirs(empty)       # nothing to measure at all
        self.app._show_t0 = autosend_start("20260101-000000"); self.app._drop_short_show("20260101-000000")
        self.assertTrue(os.path.isdir(empty))

    def test_only_the_show_just_stopped_is_judged_and_the_wall_clock_is_not_used(self):
        show = self._short_setup(4)
        older = os.path.join(self.rec_root, "20260101-000000"); os.makedirs(older)
        open(os.path.join(older, "Front.ts"), "wb").write(b"z" * 100)                    # also short, but not the one that just stopped
        self.app._show_t0 = autosend_start(self.SHORT_SET); self.app._show_t1 = self.app._show_t0 + 3600     # the clock says an hour
        self.app._drop_short_show(self.SHORT_SET)
        self.assertFalse(os.path.exists(show))                                           # the recording was 4 s
        self.assertTrue(os.path.exists(os.path.join(older, "Front.ts")))

    def test_the_length_is_a_setting_zero_turns_it_off_and_a_running_show_is_never_judged(self):
        self.assertEqual(10, self.app.s["short_show_s"])
        self.app.set_short_show(30)
        show = self._short_setup(20); self._stop_and_look()
        self.assertFalse(os.path.exists(show))                                           # 20 s is short with a 30 s rule
        self.app.set_short_show(0)
        show = self._short_setup(1); self._stop_and_look()
        self.assertTrue(os.path.exists(os.path.join(show, "Front.ts")))
        self.app.set_short_show(10)
        show = self._short_setup(1); self.app.s["show"] = True; self._stop_and_look()      # a show is on again: nothing is judged
        self.assertTrue(os.path.exists(os.path.join(show, "Front.ts")))
        for bad in (-1, 301, "x", True, None):
            with self.assertRaises(ValueError):
                self.app.set_short_show(bad)

    # --- 2026-11-25: show.json says what every file of a set is called on the 2TB -----------------------------------------
    def test_each_set_gets_a_show_json_that_goes_first_and_stays_on_the_pi(self):
        from vsapp import showfile
        show = self._auto_setup()
        self.app.name_sets(["20261124-212149"], band="Other Band", where="Boom Boom Room")
        j = showfile.read(show)
        self.assertEqual(("Other Band", "Boom Boom Room", "2026-11-24 Boom Boom Room", "Other Band Shows"), (j["band"], j["where"], j["set"], j["shows_folder"]))
        self.assertEqual("phone", j["files"]["Phones/pixel-8a/VS_20261124_212152.mp4"]["kind"])
        self.assertTrue(self.app.auto_send_tick()); self._wait_send()
        self.assertTrue(any(f.endswith("show.json") for f in self._landed()))
        self.assertTrue(os.path.exists(os.path.join(show, "show.json")))             # never cleared from the Pi
        self.assertFalse(self.app.auto_send_tick())                                 # unchanged: not rewritten, not sent again

    def test_a_streamed_only_show_gets_no_show_json(self):
        """the owner, 2026-11-29: show.json is only for recorded shows. A show folder with nothing recorded in it (stream only) stays bare."""
        from vsapp import showfile
        show = self._auto_setup()
        bare = os.path.join(self.rec_root, "20261125-190000"); os.makedirs(bare)
        self.app.name_sets(["20261124-212149", "20261125-190000"], band="Other Band")
        self.app.auto_send_tick()
        self.assertTrue(os.path.exists(os.path.join(show, "show.json")))             # recorded: has one
        self.assertFalse(os.path.exists(os.path.join(bare, "show.json")))            # streamed only: none

    def test_renaming_a_sent_set_sends_its_show_json_again(self):
        show = self._auto_setup()
        self.assertTrue(self.app.auto_send_tick()); self._wait_send()
        self.assertFalse(self.app.auto_send_tick())
        self.app.name_sets(["20261124-212149"], band="Another Band")
        self.assertTrue(self.app.auto_send_tick()); self._wait_send()
        from vsapp import showfile
        self.assertEqual("Another Band", showfile.read(show)["band"])

    def test_stefans_channel_list_names_the_wavs_when_the_desk_has_no_names(self):
        # 2026-11-25: the mixer sat on its Default show (no names); the owner's list: USB 11 Guit1 ... 32 Ipod R. A mixer name wins.
        from vsapp import showfile
        show = self._auto_setup()
        os.makedirs(os.path.join(show, "x Audio")); open(os.path.join(show, "x Audio", "Ch25.wav"), "wb").write(b"w")
        open(os.path.join(show, "x Audio", "Ch19.wav"), "wb").write(b"w"); open(os.path.join(show, "x Audio", "Ch32.wav"), "wb").write(b"w")
        self.app.s["desk_names"] = {"32": "PHONE"}
        self.app.name_sets(["20261124-212149"], band="Other Band")
        f = showfile.read(show)["files"]
        self.assertEqual("Audio/25 Kick.wav", f["x Audio/Ch25.wav"]["to"]); self.assertEqual("Audio/19 Keys.wav", f["x Audio/Ch19.wav"]["to"])
        self.assertEqual("Audio/32 PHONE.wav", f["x Audio/Ch32.wav"]["to"])

    # --- 2026-12-02 (shared audio map, step 3): the video app reads the shared channel list ----------------------------------------
    def _map_file(self, **parts):
        from vsapp import audio_map
        m = audio_map.defaults(); m.update(parts)
        p = os.path.join(self.dir, "audio_map.json")
        with open(p, "w") as fh:
            json.dump(m, fh)
        self.app.audio_map_path = p
        return p

    def test_with_no_shared_list_the_channels_are_as_before(self):
        a = self.app.set_audio("20261124-212149")
        self.assertEqual(([7, 8], list(range(11, 33)), "Kick"), (a["stream"], a["inputs"], a["names"]["25"]))

    def test_record_notes_the_shared_channel_list_in_the_set(self):
        self._map_file(roles={"stream": [9, 10], "beat": [25, 26]}, names={"25": "Bombo"},
                       groups={"mixes": list(range(1, 11)), "inputs": list(range(11, 31)), "drums": [25]})
        self.app.start_show()
        st = self.app.s["sets"][setnames.stamp(self.app._show_t0)]
        self.assertEqual({"stream": [9, 10], "inputs": list(range(11, 31)), "names": {"25": "Bombo"}}, st["audio"])

    def test_a_broken_shared_list_records_with_the_usual_channels(self):
        p = os.path.join(self.dir, "audio_map.json"); open(p, "w").write("{nope"); self.app.audio_map_path = p
        self.app.start_show()
        self.assertEqual([1, 2], self.app.s["sets"][setnames.stamp(self.app._show_t0)]["audio"]["stream"])   # the usual = the main mix

    def test_a_set_is_filed_by_the_channel_list_it_was_recorded_with(self):
        from vsapp import showfile
        show = self._auto_setup()
        for ch in (7, 9, 10, 25, 31):
            os.makedirs(os.path.join(show, "x Audio"), exist_ok=True); open(os.path.join(show, "x Audio", "Ch%02d.wav" % ch), "wb").write(b"w")
        self.app.s.setdefault("sets", {})["20261124-212149"] = {"start": autosend_mod.show_start("20261124-212149"), "stop": None, "band": "", "where": "", "cameras": {},
                                                                 "audio": {"stream": [9, 10], "inputs": list(range(11, 31)), "names": {"25": "Bombo"}}}
        self._map_file()                                   # the shared list says 7+8 now: the set keeps what it was recorded with
        self.app.name_sets(["20261124-212149"], band="Other Band")
        f = showfile.read(show)["files"]
        self.assertEqual(("mix", "L"), (f["x Audio/Ch09.wav"]["kind"], f["x Audio/Ch09.wav"]["side"]))
        self.assertEqual("Audio/More channels/07 USB 7.wav", f["x Audio/Ch07.wav"]["to"])
        self.assertEqual("Audio/25 Bombo.wav", f["x Audio/Ch25.wav"]["to"])
        self.assertEqual("extra", f["x Audio/Ch31.wav"]["kind"])                          # not one of that set's inputs

    def test_a_set_recorded_before_the_shared_list_keeps_7_and_8(self):
        from vsapp import showfile
        show = self._auto_setup()
        os.makedirs(os.path.join(show, "x Audio")); open(os.path.join(show, "x Audio", "Ch07.wav"), "wb").write(b"w")
        self._map_file(roles={"stream": [9, 10], "beat": [25, 26]})
        self.app.name_sets(["20261124-212149"], band="Other Band")
        self.assertEqual("mix", showfile.read(show)["files"]["x Audio/Ch07.wav"]["kind"])

    def test_phone_files_that_went_straight_to_the_mac_before_kinds_were_kept_are_named_too(self):
        # 2026-11-25: the Moto's Boom Boom Room videos (2026-11-24) were recorded with no kind; their dest is on the Mac, not the Pi
        from vsapp import showfile
        show = self._auto_setup()
        self.app.collector.verified("moto", 7, "VS_20261124_212150.mp4", 100, "a" * 64, dest="/Volumes/2TB Storage/video_streamer/inbox/moto/VS_20261124_212150.mp4")
        self.app.collector.verified("moto", 8, "VS_20261124_212151.mp4", 100, "b" * 64, dest="/mnt/vs/pirecord/video_streamer/phones/moto/VS_20261124_212151.mp4")
        self.app.name_sets(["20261124-212149"], band="Other Band")
        d = showfile.read(show)["direct"]
        self.assertIn("moto/VS_20261124_212150.mp4", d); self.assertNotIn("moto/VS_20261124_212151.mp4", d)     # that one is on PI RECORD

    def test_a_set_from_before_names_were_given_is_an_unnamed_set(self):
        from vsapp import showfile
        show = self._auto_setup()
        self.app.auto_send_tick(); self._wait_send()
        self.assertEqual(("2026-11-24 Unnamed set", "Unnamed sets"), (showfile.read(show)["set"], showfile.read(show)["shows_folder"]))

    def test_record_takes_the_next_sets_band_and_where_and_the_cameras_names(self):
        self.app.report(rep("a"), server_ip="192.168.8.161")
        self.app.set_next(band="Other Band", where="Boom Boom Room")
        self.app.start_show()
        sid = self.app.show_tag()
        got = self.app.s["sets"][sid]
        self.assertEqual(("Other Band", "Boom Boom Room"), (got["band"], got["where"]))
        self.assertIn("a", got["cameras"])
        self.app.stop_show()
        self.assertIsNotNone(self.app.s["sets"][sid]["stop"])

    def test_the_state_offers_known_bands_typed_bands_and_past_venues(self):
        os.makedirs(os.path.join(self.dir, "assets", "The Band", "logos")); self.app.reload_assets()
        self.app.name_sets(["20261120-210000"], band="Another Band", where="Kilowatt")
        self.app.set_next(band="Other Band", where="Boom Boom Room")
        n = self.app.state()["naming"]
        self.assertEqual({"band": "Other Band", "where": "Boom Boom Room"}, n["next"])
        self.assertEqual(["The Band"], n["bands_with_logo"])
        self.assertEqual(["Another Band", "Other Band"], n["bands_typed"])
        self.assertEqual(["Boom Boom Room", "Kilowatt"], n["venues"])

    def test_a_band_with_a_logo_and_past_sets_is_listed_once_in_one_plain_list(self):
        """2026-11-30 (the owner): "the band plus a smaller logo text ... highlights both". A band in assets AND in a past set was in both lists."""
        os.makedirs(os.path.join(self.dir, "assets", "Other Band", "logos")); self.app.reload_assets()
        self.app.name_sets(["20261120-210000"], band="Other Band"); self.app.name_sets(["20261121-210000"], band="Another Band")
        n = self.app.naming_view()
        self.assertEqual(["Another Band", "Other Band"], n["bands"])
        self.assertEqual(["Other Band"], n["bands_with_logo"]); self.assertEqual(["Another Band"], n["bands_typed"])     # the typed list no longer repeats it

    def _made_band(self, band):
        self.made = []; self._fake_logo(band, self.app.made_logos_dir); self.app.reload_assets()

    def test_deleting_a_made_band_removes_its_text_logo_and_takes_it_off_the_list_but_not_the_past_sets(self):
        self._made_band("Another Band"); self.app.name_sets(["20261120-210000"], band="Another Band"); self.app.set_next(band="Another Band")
        out = self.app.delete_band("Another Band")
        self.assertTrue(out["removed_files"])
        self.assertFalse(os.path.exists(os.path.join(self.app.made_logos_dir, "Another Band")))
        self.assertNotIn("Another Band", self.app.naming_view()["bands"]); self.assertEqual("", self.app.s["next_set"]["band"])
        self.assertEqual("Another Band", self.app.s["sets"]["20261120-210000"]["band"])               # history is not rewritten
        self.app.set_next(band="Another Band")                                                         # typing it again brings it back
        self.assertIn("Another Band", self.app.naming_view()["bands"])

    def test_deleting_a_band_with_its_own_assets_folder_hides_it_and_never_deletes_the_files(self):
        d = os.path.join(self.dir, "assets", "The Band", "logos"); os.makedirs(d)
        open(os.path.join(d, "x.ts"), "wb").write(b"ts"); self.app.reload_assets()
        out = self.app.delete_band("The Band")
        self.assertFalse(out["removed_files"]); self.assertTrue(os.path.isfile(os.path.join(d, "x.ts")))
        self.assertNotIn("The Band", self.app.naming_view()["bands"])

    def test_a_band_cannot_be_deleted_while_its_set_records_and_nonsense_is_refused(self):
        self._made_band("Another Band"); self.app.set_next(band="Another Band"); self.app.start_show()
        with self.assertRaises(ValueError): self.app.delete_band("Another Band")
        self.assertTrue(os.path.isdir(os.path.join(self.app.made_logos_dir, "Another Band")))
        self.app.stop_show()
        for bad in ("", "../x", "a/b", None, 5):
            with self.assertRaises(ValueError): self.app.delete_band(bad)

    def test_deleting_the_band_on_screen_switches_the_screen_to_no_band(self):
        self._made_band("Another Band"); self.app.set_band("Another Band")
        self.app.delete_band("Another Band")
        self.assertIsNone(self.app.s["band"])

    def test_picking_a_known_band_for_the_next_set_switches_its_logo_too(self):
        os.makedirs(os.path.join(self.dir, "assets", "The Band", "logos")); self.app.reload_assets()
        self.app.set_next(band="The Band")
        self.assertEqual("The Band", self.app.s["band"])
        self.app.name_sets(["20261120-210000"], band="Another Band")                       # renaming an old set never touches the screen
        self.assertEqual("The Band", self.app.s["band"])

    def _fake_logo(self, band, out_dir, size="1080p"):
        self.sizes = getattr(self, "sizes", []) + [size]
        b = os.path.join(out_dir, band); os.makedirs(os.path.join(b, "logos"), exist_ok=True)
        open(os.path.join(b, "corner-logo.png"), "wb").write(b"png"); open(os.path.join(b, "logos", band + ".ts"), "wb").write(b"ts")
        self.made.append(band); return ""

    def _wait_logos(self):
        for th in list(self.app._logo_threads):
            th.join(5)

    def test_a_new_band_gets_its_text_logo_and_the_screen_switches_to_it(self):
        self.made = []; self.app.make_text_logo = self._fake_logo
        self.app.set_next(band="Other Band"); self._wait_logos()
        self.assertEqual(["Other Band"], self.made)
        self.assertEqual("Other Band", self.app.s["band"]); self.assertIn("Other Band", self.app.assets)
        self.assertTrue(self.app.corner_logo().endswith(os.path.join("band_logos", "Other Band", "corner-logo.png")))
        self.assertNotIn("Other Band", self.app.state()["naming"]["bands_typed"])        # it has a logo now: listed with those
        self.app.set_next(band="Other Band"); self._wait_logos()
        self.assertEqual(["Other Band"], self.made)                                     # made once

    def test_made_cards_are_checked_at_start_at_the_show_size(self):
        self._made_band("Other Band"); self._made_band("Another Band"); self.app.s["size"] = "720p"
        self.made = []; self.sizes = []; self.app.make_text_logo = self._fake_logo
        self.app.text_logos_check(); self._wait_logos()
        self.assertEqual(["Another Band", "Other Band"], sorted(self.made)); self.assertEqual(["720p", "720p"], self.sizes)

    def test_while_recording_the_text_logo_waits_for_stop(self):
        self.made = []; self.app.make_text_logo = self._fake_logo
        self.app.start_show(); self.app.set_next(band="Another Band"); self._wait_logos()
        self.assertEqual([], self.made)                                             # never during a set: the Pi's CPU is busy
        self.app.stop_show(); self._wait_logos()
        self.assertEqual(["Another Band"], self.made)

    def test_show_cards_carry_the_band_where_and_a_readable_title(self):
        show = self._auto_setup()
        self.app.name_sets(["20261124-212149"], band="Other Band", where="Boom Boom Room")
        card = [c for c in self.app.shows_view() if c["id"] == "20261124-212149"][0]
        self.assertEqual(("Other Band", "Boom Boom Room", "2026-11-24 Boom Boom Room"), (card["band"], card["where"], card["set"]))
        self.assertEqual("Other Band at Boom Boom Room", card["title"]); self.assertEqual("Tue 24 Nov, 21:21", card["when"])

    def test_record_with_the_same_band_as_the_last_set_nudges_quietly(self):
        self.app.set_next(band="Other Band")
        self.app.start_show(); self.t[0] += 1800; self.app.stop_show()
        self.t[0] += 1200                                                           # 20 min later: maybe another band now
        self.app.start_show()
        self.assertEqual("Other Band", (self.app.state()["naming"].get("nudge") or {}).get("band"))
        self.t[0] += 11
        self.assertIsNone(self.app.state()["naming"].get("nudge"))                 # gone by itself after 10 s
        self.app.stop_show(); self.t[0] += 300; self.app.start_show()              # back to back (5 min): the same band, no nudge
        self.assertIsNone(self.app.state()["naming"].get("nudge"))

    def test_stopping_a_show_and_finishing_a_camera_file_wake_the_after_show_jobs_at_once(self):
        """2026-12-12: the copy began about 70 s after Stop: the sound for the camera file (up to a 15 s tick), then up to a 10 s tick for the send."""
        show = self._auto_setup()
        self.assertFalse(self.app.take_kick())
        self.app.start_show(); self.assertFalse(self.app.take_kick())
        self.app.stop_show()
        self.assertTrue(self.app.take_kick()); self.assertFalse(self.app.take_kick())      # once
        from unittest import mock
        with mock.patch("vsapp.app.deskmux_mod.pending", return_value=[("usb.mp4", 1)]), mock.patch("vsapp.app.deskmux_mod.process", return_value=None):
            self.assertTrue(self.app.deskmux_tick())                                        # the sound is added to the camera file...
            for _ in range(100):
                if not self.app._deskmux_busy: break
                time.sleep(0.05)
        self.assertTrue(self.app.take_kick())                                               # ...and the copy is told to look at once

    def test_the_newest_show_is_sent_first_not_after_every_old_show_has_been_looked_at(self):
        """2026-12-12: after a test show the Pi spent about 2 minutes on show.json and manifests of 18 shows from last month before it sent the show just recorded."""
        from unittest import mock
        show = self._auto_setup()
        for name in ("20261124-220315", "20261125-200000", "20261212-182135"):
            os.makedirs(os.path.join(self.rec_root, name)); open(os.path.join(self.rec_root, name, "usb.ts"), "wb").write(b"u" * 1000)
        order = []
        real = __import__("vsapp.sender", fromlist=["send_show"]).send_show
        def spy(folder, *a, **k):
            order.append(os.path.basename(folder)); return real(folder, *a, **k)
        with mock.patch("vsapp.app.sender_mod.send_show", side_effect=spy):
            for _ in range(4):
                if not self.app.auto_send_tick(): break
                self._wait_send()
        self.assertEqual("20261212-182135", order[0])                                 # the show just recorded goes first
        self.assertEqual(sorted(order, reverse=True), order)                          # then newest to oldest

    def test_an_empty_file_or_one_that_keeps_failing_does_not_hold_up_newer_shows(self):
        from unittest import mock
        show = self._auto_setup()
        open(os.path.join(show, "dead-camera.ts"), "wb").close()                      # 0 bytes: a camera that died at the start
        newer = os.path.join(self.rec_root, "20261124-220315"); os.makedirs(newer)
        open(os.path.join(newer, "usb.ts"), "wb").write(b"u" * 1000)
        real = sender_mod_real = __import__("vsapp.sender", fromlist=["send_show"]).send_show
        def flaky(folder, *a, **k):                                                   # the older show's video is refused every time
            r = real(folder, *a, **k)
            if folder.endswith("212149"):
                r.failed.append(("Front.ts", "refused")); r.failed_rels.append("Front.ts"); r.sent.pop("Front.ts", None)
            return r
        with mock.patch("vsapp.app.sender_mod.send_show", side_effect=flaky):
            self.assertTrue(self.app.auto_send_tick()); self._wait_send()            # the older show: its Front.ts fails
            self.assertTrue(self.app.auto_send_tick()); self._wait_send()            # next tick: the newer show, not the same one again
        self.assertTrue(any(f.endswith("usb.ts") for f in self._landed()))

    def test_nothing_is_sent_during_a_show_or_while_paused(self):
        self._auto_setup()
        self.app.start_show()
        self.assertFalse(self.app.auto_send_tick())
        self.app.stop_show(); self.app.pause_copy(True)
        self.assertFalse(self.app.auto_send_tick())
        self.app.pause_copy(False)
        self.assertTrue(self.app.auto_send_tick()); self._wait_send()

    # --- 2026-11-24: one glance (the activity bar) and the show cards ---------------------------------------------------------
    def test_the_activity_bar_says_what_is_left_how_long_and_what_is_next(self):
        self._auto_setup(archive=True)
        self.app.targets["mac"].info = {"archive": True, "label": "2TB"}
        self.app.mac = self._Mac()
        self.app.report(rep("a", recording=False, files=[{"id": 9, "name": "VS_20261124_212151.mp4", "size": 30_000_000, "t": 1}]), "1.2.3.4")
        self.app.refresh_activity()                                                 # run_forever does this every 3 s
        a = self.app.state()["activity"]
        self.assertEqual("copying", a["state"])
        self.assertEqual(3, a["files_left"])                                       # the phone's file, the Pi's Front.ts and its phone video
        self.assertEqual(0, a["eta_s"]); self.assertNotIn("about", a["line"])        # 2026-12-12: a copy that has just begun has no measured speed yet: no guessed time
        self.assertEqual(["phone", "pi", "pi"], [x["from"] for x in a["next"]][:3])
        self.app.start_show()
        self.assertEqual("recording", self.app.state()["activity"]["state"])

    # --- 2026-12-12: the copy watchdog: "2.1 GB left, done in 1 minute" while nothing moved --------------------------------------------
    def _watch_setup(self):
        self._auto_setup(archive=True)
        link = self.app.targets["mac"]
        link.info = {"archive": True, "label": "2TB", "ready": True, "free_gb": 500.0, "floor_gb": 20.0, "ips": ["192.168.8.130"], "rx_bytes": 1000,
                     "active": [{"pid": "a", "name": "VS_1.mp4", "got": 100, "size": 5_000_000_000}]}
        self.clock = [100.0]; link.ok_at = 100.0; link.ips = ["192.168.8.130"]; link.name = "showmac.local"; link.rtt_s = 0.05
        link.now = lambda: self.clock[0]; self.app.now = lambda: self.clock[0]
        link.reachable = lambda: link.clock_ok() ; link.clock_ok = lambda: self.clock[0] - link.ok_at <= 20.0
        self.app.mac = self._Mac()
        self.app.report(rep("a", recording=False, files=[{"id": 9, "name": "VS_20261124_212151.mp4", "size": 2_000_000_000, "t": 1}]), "1.2.3.4")
        return link

    def _look(self, secs=0.0, rx=None, up=True):
        self.clock[0] += secs
        link = self.app.targets["mac"]; link.ok_at = self.clock[0] if up else -1e9
        if rx is not None:
            link.info["rx_bytes"] = rx
        self.app.refresh_activity(); return self.app.state()["activity"]

    def test_a_copy_that_lands_no_bytes_for_twenty_seconds_says_stalled_and_never_a_time_left(self):
        self._watch_setup()
        a = self._look(0, 1000); self.assertFalse(a.get("stalled"))
        a = self._look(10, 1000); self.assertFalse(a.get("stalled"))                    # ten quiet seconds: not yet
        a = self._look(15, 1000)
        self.assertTrue(a["stalled"]); self.assertEqual("stalled", a["state"])
        self.assertEqual(0, a["eta_s"]); self.assertNotIn("min", a["line"].replace("Copying", ""))
        self.assertTrue(a["why"])                                                        # and it says why, in words

    def test_a_copy_that_moves_shows_a_time_from_the_recent_speed_not_a_default(self):
        self._watch_setup()
        self._look(0, 0); self._look(5, 10_000_000); a = self._look(5, 20_000_000)         # 2 MB/s
        self.assertFalse(a.get("stalled")); self.assertGreater(a["eta_s"], 0)
        left = a["left_gb"] * 1e9
        self.assertAlmostEqual(left / 2e6, a["eta_s"], delta=left / 2e6 * 0.25 + 2)

    def test_the_reason_names_a_name_that_points_at_an_old_address(self):
        link = self._watch_setup()
        link.base = "http://showmac.local:9300"; link.ips = ["192.168.8.130"]
        self.app._resolve = lambda host: "192.168.68.51"                                  # what the Pi's lookup still says
        self._look(0, 1000, up=False); a = self._look(25, 1000, up=False)
        self.assertTrue(a["stalled"]); self.assertEqual("stale_name", a["why_code"]); self.assertIn("192.168.68.51", a["why"])

    def test_the_macs_own_wait_for_a_file_is_named_when_nothing_else_explains_the_stall(self):
        link = self._watch_setup()
        link.info["rx_idle_s"] = 47.0
        self._look(0, 1000); a = self._look(25, 1000)
        self.assertEqual("waiting_for_sender", a["why_code"]); self.assertIn("VS_1.mp4", a["why"]); self.assertIn("47 s", a["why"])

    def test_a_file_announced_by_a_phone_that_left_long_ago_is_not_a_copy_in_progress_that_stalls(self):
        """2026-12-12: a phone's file announced at the Mac (0 of 265 MB, nothing since the last show) kept the whole copy "trying" and "stalled" for hours."""
        link = self._watch_setup()
        link.info["rx_idle_s"] = 5000.0                                               # nothing has arrived for over an hour
        self.app.registry.forget("a")                                                 # and the phone has left
        self._look(0, 1000); a = self._look(60, 1000)
        self.assertNotEqual("stalled", a["state"]); self.assertFalse(a["stalled"])
        link.info["rx_idle_s"] = 30.0                                                 # the same file with bytes coming a moment ago: a copy under way
        self._look(0, 1000); a = self._look(25, 1000)
        self.assertTrue(a["stalled"])

    def test_a_file_waiting_out_its_retry_counts_down_and_retry_now_clears_it(self):
        self._watch_setup()
        self.app._send_backoff = {("20261124-212149", "Front.ts"): (2, time.monotonic() + 120.0)}
        self.app._send["failed"] = [["Front.ts", "No route to host"]]
        self._look(0, 1000); a = self._look(25, 1000)
        self.assertEqual("retry_wait", a["why_code"]); self.assertTrue(a["can_retry"]); self.assertGreater(a["retry_in_s"], 60)
        self.assertEqual(1, self.app.retry_copy_now())
        self.assertEqual({}, self.app._send_backoff)
        self.assertEqual(0, self.app.retry_copy_now())

    def test_a_slow_copy_to_a_mac_on_2_4_ghz_suggests_the_faster_wifi_and_never_when_it_is_fast_or_on_5(self):
        """2026-12-11 (E2): it only suggests; nothing is switched."""
        self._auto_setup(archive=True)
        self.app.mac = self._Mac()
        self.app.report(rep("a", recording=False, files=[{"id": 9, "name": "VS_20261124_212151.mp4", "size": 30_000_000, "t": 1}]), "1.2.3.4")
        def line(band, bps):
            self.app.targets["mac"].info = {"archive": True, "label": "2TB", "wifi": {"name": "Venue Old", "band": band, "rate": 72}}
            self.app._mac_bps = bps
            self.app._slow_since = None if bps > 8e6 else 0.0
            self.app.now = lambda: 600.0                                  # slow for ten minutes
            self.app.refresh_activity(); return self.app.state()["activity"].get("hint", "")
        self.assertIn("2.4 GHz", line("2.4 GHz", 3e6)); self.assertIn("Venue Old", line("2.4 GHz", 3e6))
        self.assertEqual("", line("5 GHz", 3e6))                          # already on 5 GHz: nothing to suggest
        self.assertEqual("", line("2.4 GHz", 12e6))                       # copies are fast: say nothing

    def test_the_copy_speed_test_measures_the_link_remembers_it_and_says_cable_or_wifi_and_how_long_a_copy_would_take(self):
        """2026-12-12: compare Wi-Fi with the cable without a real copy; the Files card says what the rest would take."""
        self._auto_setup(archive=True)
        link = self.app.targets["mac"]; link.ready = lambda: True
        link.nets = lambda: [("eth0", __import__("ipaddress").ip_interface("127.0.0.1/8"))]                    # this "network" is the wired one
        link.reachable = lambda: True
        self.app.copy_speed_test(mb=2)
        for _ in range(100):
            if self.app._speedtest and not self.app._speedtest_running: break
            time.sleep(0.1)
        r = self.app._speedtest
        self.assertTrue(r["ok"]); self.assertEqual("cable", r["via"]); self.assertGreater(r["mbit_s"], 0)
        ev = [x for x in (json.loads(l) for l in open(self.app.log_path)) if x["ev"] == "copy_speed_test"]
        self.assertEqual(1, len(ev)); self.assertEqual("cable", ev[0]["via"])
        a = self.app._activity_view()
        self.assertIn("Cable", a["speedtest"]["line"]); self.assertIn("Mbit/s", a["speedtest"]["line"])
        link.nets = lambda: [("wlan0", __import__("ipaddress").ip_interface("10.9.9.0/24"))]
        self.app.copy_speed_test(mb=2)
        for _ in range(100):
            if not self.app._speedtest_running: break
            time.sleep(0.1)
        self.assertEqual("wifi", self.app._speedtest["via"]); self.assertIn("Wi-Fi", self.app._activity_view()["speedtest"]["line"])

    def test_the_speed_test_waits_for_the_show_to_end_and_for_a_running_copy(self):
        self._auto_setup(archive=True)
        link = self.app.targets["mac"]; link.ready = lambda: True
        self.app._send = {"running": True}
        with self.assertRaises(ValueError): self.app.copy_speed_test(mb=1)
        self.app._send = {"running": False}; self.app.start_show()
        with self.assertRaises(ValueError): self.app.copy_speed_test(mb=1)

    def test_a_slow_copy_on_5_ghz_wifi_says_so_plainly_after_half_a_minute_and_how_much_faster_a_cable_would_be(self):
        """2026-12-12: the Mac was on a congested 5 GHz channel, the copy crawled at 0.3 MB/s, and nothing said anything (the old hint wanted 2.4 GHz)."""
        link = self._watch_setup()
        link.info["wifi"] = {"name": "Venue Wifi", "band": "5 GHz", "rate": 1441}
        def hint(secs, rate, rtt=0.05, fast=""):
            self.clock[0] += secs; link.rtt_s = rtt; self.app.s["fast_network"] = fast
            return self.app._wifi_hint(3, True, link, rate=rate, trying=True)
        self.assertEqual("", hint(0, 300_000))                                           # just noticed: not yet
        self.assertEqual("", hint(20, 300_000))
        h = hint(15, 300_000)                                                            # 35 s of crawling
        self.assertIn("slow on Venue Wifi", h); self.assertIn("cable", h); self.assertIn("20 times faster", h)
        h2 = hint(1, 300_000, fast="Party Net 5G")
        self.assertIn("Join Party Net 5G", h2); self.assertIn("cable", h2)
        self.assertNotIn("Join", hint(1, 300_000, fast="Venue Wifi"))                     # already on it: only the cable is left to suggest
        self.assertEqual("", hint(1, 6_000_000))                                         # fast again: nothing, and the timer starts over
        self.assertEqual("", hint(40, 6_000_000))

    def test_no_slow_wifi_warning_over_a_cable_or_when_nothing_is_moving(self):
        """2026-12-20: with the Mac on Ethernet the page still said "slow on <Wi-Fi> (0.0 Mbit/s)" while a few tiny files went between big ones."""
        link = self._watch_setup()
        link.info["wifi"] = {"name": "Venue Wifi", "band": "5 GHz", "rate": 1441}; link.rtt_s = 0.05
        self.app._wifi_hint(3, True, link, rate=300_000, trying=True); self.clock[0] += 60
        self.assertIn("slow on Venue Wifi", self.app._wifi_hint(3, True, link, rate=300_000, trying=True))
        self.assertEqual("", self.app._wifi_hint(3, True, link, rate=0.0, trying=True))                  # nothing is moving: not "slow"
        link._on_wired = lambda: True
        self.assertEqual("", self.app._wifi_hint(3, True, link, rate=300_000, trying=True))              # over the cable: not the Wi-Fi's fault

    def test_a_link_whose_answers_take_over_half_a_second_counts_as_slow_even_before_the_speed_is_known(self):
        link = self._watch_setup()
        link.info["wifi"] = {"name": "Venue Wifi", "band": "5 GHz", "rate": 300}
        link.rtt_s = 1.2; self.app.s["fast_network"] = ""
        self.assertEqual("", self.app._wifi_hint(3, True, link, rate=None, trying=True))
        self.clock[0] += 40
        self.assertIn("slow on Venue Wifi", self.app._wifi_hint(3, True, link, rate=None, trying=True))

    def test_the_activity_bar_says_which_phone_is_held_back_because_it_is_on_air(self):
        # 2026-12-11: the Pixel stayed on air (manual control, no show) and its files never moved; the bar only said "Copying"
        self._auto_setup(archive=True)
        self.app.targets["mac"].info = {"archive": True, "label": "2TB"}
        self.app.mac = self._Mac()
        self.app._copy_busy = lambda aid: aid == "a"                                # it is the camera on air
        self.app.collector.busy = lambda pid: pid == "a"
        self.app.report(rep("a", recording=False, files=[{"id": 9, "name": "VS_20261124_212151.mp4", "size": 30_000_000, "t": 1}]), "1.2.3.4")
        self.app.auto_send_tick(); self._wait_send()                               # the Pi's own files can go; the phone's cannot
        self.app.refresh_activity()
        a = self.app.state()["activity"]
        self.assertEqual("waiting", a["state"])
        self.assertIn("Waiting for Pixel 8a: it is on air", a["line"])
        self.assertIn("Logo", a["line"])
        self.app._copy_busy = lambda aid: False
        self.app.collector.busy = lambda pid: False
        self.app.refresh_activity()
        self.assertNotIn("on air", self.app.state()["activity"]["line"])

    def test_when_everything_is_on_the_2tb_the_bar_says_so(self):
        self._auto_setup(archive=True)
        self.app.auto_send_tick(); self._wait_send()
        self.app.refresh_activity()
        a = self.app.state()["activity"]
        self.assertEqual(("done", 0), (a["state"], a["files_left"])); self.assertIn("Computer", a["line"]); self.assertNotIn("2TB", a["line"])

    def test_each_file_sent_to_the_mac_leaves_a_log_line_with_its_speed_and_where_the_time_went(self):
        """2026-12-12: one cabled run must say whether the limit is the wire, the hash, the pieces or the Mac's disk."""
        self._auto_setup(archive=True)
        self.assertTrue(self.app.auto_send_tick()); self._wait_send()
        lines = [x for x in (json.loads(l) for l in open(self.app.log_path)) if x["ev"] == "send_file"]
        self.assertTrue(lines)
        l = lines[0]
        for k in ("show", "file", "size", "mbps", "hash_s", "read_s", "send_s", "body_s", "verify_s", "total_s", "pieces"):
            self.assertIn(k, l)

    def test_a_show_card_groups_its_video_and_audio_and_says_where_each_copy_is(self):
        show = self._auto_setup(archive=True)
        os.makedirs(os.path.join(show, "20261124-212149 Audio"))
        for ch in (1, 2):
            open(os.path.join(show, "20261124-212149 Audio", f"Ch{ch:02d}.wav"), "wb").write(b"w" * 1000)
        open(os.path.join(show, "20261124-212149 Audio", "gaps.log"), "w").write("a\nb\n")
        card = self.app.shows_view()[0]
        self.assertEqual("20261124-212149", card["id"])
        self.assertEqual({"Front.ts", "VS_20261124_212152.mp4"}, {v["name"] for v in card["video"]})
        self.assertEqual((2, 2), (card["audio"]["channels"], card["audio"]["gaps"]))
        self.assertTrue(all(v["pi"] and v["mac"] is None for v in card["video"]))
        self.app.auto_send_tick(); self._wait_send()
        card = self.app.shows_view()[0]
        self.assertTrue(all(v["mac"] == "2tb" and not v["pi"] for v in card["video"]))   # moved: listed from the record
        self.assertEqual("2tb", card["audio"]["mac"]); self.assertEqual("safe", card["status"])

    def test_a_set_whose_files_are_all_on_a_computer_but_not_confirmed_on_the_2tb_is_not_waiting_to_copy(self):
        """2026-12-11: five files on the 2TB, two with no record the helper could confirm: the card said "waiting" with Prioritize for ever."""
        show = self._auto_setup(archive=True)
        self.app.auto_send_tick(); self._wait_send()
        rec = self.app._sent_record()
        for files in rec.values():
            for v in files.values():
                v[2:] = [True, "Mac disk"]                                              # on a Mac's disk: the helper has not said "the 2TB"
        with open(self.app._sent_path(), "w") as fh:
            json.dump(rec, fh)
        card = self.app.shows_view()[0]
        self.assertEqual("on_mac", card["status"]); self.assertEqual("mac", card["state"])      # nothing left to copy: not "waiting"
        self.assertTrue(card["allowed"])                                                         # (it was allowed to copy: that alone is not work)

    def test_a_set_with_a_file_still_on_a_phone_or_the_pi_is_still_waiting_when_allowed(self):
        self._auto_setup(archive=True)
        card = self.app.shows_view()[0]
        self.assertNotEqual("on_mac", card["status"])
        self.assertIn(card["state"], ("waiting", "held", "copying"))

    def test_the_archive_names_each_file_by_its_device_first(self):
        """2026-12-11 (the owner): he scans the archive for the device ("Pixel 8a", "USB camera 2"), not for VS_2026...mp4."""
        self._auto_setup(archive=True)
        self.app.auto_send_tick(); self._wait_send()
        card = self.app.shows_view()[0]
        self.assertEqual("done", card["state"])
        entry = self.app._archive_view([card])[0]
        for v in card["video"]:
            self.assertIn(f"{v['source']} \u00b7 {v['name']}", entry["files"])
        self.assertTrue(all(" \u00b7 " in f for f in entry["files"]))

    def test_two_phones_files_with_the_same_name_are_both_listed(self):
        """2026-12-11: a Pixel 8a and a moto both named their file VS_..._204822.mp4; the card kept one, so a set with a file still on a phone said "good"."""
        self._auto_setup(archive=True)
        self.app.s["angles"]["pixel-8a"] = {"name": "Pixel 8a", "port": 9001}; self.app.s["angles"]["moto"] = {"name": "Moto", "port": 9002}
        self.app.report(rep("pixel-8a", recording=False, files=[{"id": 9, "name": "VS_20261124_212152.mp4", "size": 30_000_000, "t": 1}]), "1.2.3.4")
        self.app.report(rep("moto", recording=False, files=[{"id": 4, "name": "VS_20261124_212152.mp4", "size": 40_000_000, "t": 1}]), "1.2.3.5")
        rows = [(v["source"], v["name"], v["phone"]) for v in self.app.shows_view()[0]["video"] if v["name"] == "VS_20261124_212152.mp4"]
        self.assertEqual(2, len(rows), rows)
        self.assertEqual({"Moto", "Pixel 8a"}, {r[0] for r in rows})
        self.assertNotEqual("done", self.app.shows_view()[0]["state"])

    def test_this_macs_own_camera_recording_is_a_row_with_the_check_once_the_helper_says_it_is_in_the_show(self):
        """2026-12-11: the Mac camera reports no files; the helper that files them says which show holds one."""
        self._auto_setup(archive=True)
        self.app.targets["mac"].info = {"archive": True, "filer": {"mac_camera": {"20261124-212149": [{"name": "Mac camera.mov", "size": 95_000_000}]}}}
        rows = [v for v in self.app.shows_view()[0]["video"] if v["source"] == "Mac camera"]
        self.assertEqual(1, len(rows)); self.assertEqual(("Mac camera.mov", "2tb", False), (rows[0]["name"], rows[0]["mac"], rows[0]["phone"]))
        self.assertAlmostEqual(0.1, rows[0]["size_gb"], places=1)
        self.app.targets["mac"].info = {"archive": True}
        self.assertEqual([], [v for v in self.app.shows_view()[0]["video"] if v["source"] == "Mac camera"])

    def test_a_finished_set_names_the_angles_that_were_expected_but_have_no_video(self):
        """2026-12-11: "N angles missing": the cameras that were on when the set started and left no video row, never the screens or guests."""
        self._auto_setup(archive=True)
        sid = "20261124-212149"
        row = self.app.shows_view()[0]["video"][0]["source"]                           # the camera that did leave a file
        st = self.app.s.setdefault("sets", {}).setdefault(sid, {"start": 1.0, "band": "", "where": "", "cameras": {}})
        st.update(stop=2.0, expect=[row, "Keys", "Drums"])
        card = self.app.shows_view()[0]
        self.assertEqual(["Keys", "Drums"], card["missing"])
        st["expect"] = [row.upper()]                                                   # names compare without regard to case
        self.assertEqual([], self.app.shows_view()[0]["missing"])
        st.update(expect=["Keys"], stop=None)                                          # still recording: nothing is missing yet
        self.assertEqual([], self.app.shows_view()[0]["missing"])
        st.pop("expect"); st["stop"] = 2.0                                             # an older set that never kept the list
        self.assertEqual([], self.app.shows_view()[0]["missing"])

    def test_a_show_starting_keeps_the_names_of_the_cameras_that_will_record(self):
        self.app.report(rep("a"), "1.2.3.4"); self.app.report(rep("b"), "1.2.3.5")
        self.app.set_angle("a", {"name": "Front"}); self.app.set_angle("b", {"name": "Keys"})
        self.app.s["angles"]["b"]["enabled"] = False
        self.app.s["angles"]["g"] = {"name": "Guest", "guest": True, "enabled": True}
        self.app.s["angles"]["sc"] = {"name": "Slides", "guest": True, "screen": True, "enabled": True}
        self.app.start_show()
        st = list((self.app.s["sets"]).values())[-1]
        self.assertEqual(["Front"], st["expect"])                                       # not a switched-off phone, a guest or a shared screen

    def test_a_finished_set_does_not_expect_a_phone_that_was_never_connected_during_it(self):
        """2026-12-12: "2 videos missing" counted a phone that was off all night (it can never leave a video) next to the real gap."""
        self.app.report(rep("a"), "1.2.3.4"); self.app.report(rep("off"), "1.2.3.5")
        self.app.set_angle("a", {"name": "Front"}); self.app.set_angle("off", {"name": "Old phone"})
        self.t[0] += 600                                                                  # "off" is not heard from again (a past night's phone)
        self.app.report(rep("a"), "1.2.3.4"); self.t[0] += 1
        self.app.start_show()
        self.app.report(rep("late"), "1.2.3.6"); self.app.set_angle("late", {"name": "Late joiner"})    # came in after Record
        self.app.stop_show()
        st = list(self.app.s["sets"].values())[-1]
        self.assertEqual(["Front", "Late joiner"], sorted(st["expect"]))

    def test_when_the_mac_comes_back_the_files_that_failed_are_tried_at_once(self):
        """2026-12-12: a file that failed while the Mac changed Wi-Fi waited out its back-off (1, 2, 4... minutes) after the Mac was back."""
        self._auto_setup(archive=True)
        link = self.app.targets["mac"]
        self.app._send_backoff = {("20261212-140114", "usb.mp4"): (2, self.app.now() + 3000)}
        link.recovered = 0; self.app._forget_send_backoff_on_recovery()           # the first look only notes the count
        self.assertTrue(self.app._send_backoff)
        link.recovered = 1; self.app._forget_send_backoff_on_recovery()
        self.assertEqual({}, self.app._send_backoff)
        self.app._send_backoff = {("x", "y"): (1, self.app.now() + 3000)}; self.app._forget_send_backoff_on_recovery()
        self.assertTrue(self.app._send_backoff)                                    # the same recovery is not acted on twice

    def test_a_phone_file_with_no_set_time_lands_in_the_last_show_and_says_so(self):
        """2026-12-02 (the owner): a file that matches no set (a guest upload, no VS_ time) goes in the last show recorded, never vanishes."""
        self._auto_setup(archive=True)
        self.app.report(rep("a", recording=False, files=[{"id": 9, "name": "IMG_0042.mp4", "size": 30_000_000, "t": 1}]), "1.2.3.4")
        card = self.app.shows_view()[0]
        mine = [v for v in card["video"] if v["name"] == "IMG_0042.mp4"]
        self.assertEqual(1, len(mine))
        self.assertTrue(mine[0]["phone"]); self.assertTrue(mine[0].get("placed"))      # the card says where we put it

    def test_a_set_that_is_not_done_stays_listed_however_many_newer_sets_there_are(self):
        """2026-12-02 (the owner): keep showing every file until ALL are on the computer, even if it takes days."""
        self._auto_setup(archive=True)
        for i in range(10):
            d = os.path.join(self.rec_root, f"202612{i + 1:02d}-100000"); os.makedirs(d)
            open(os.path.join(d, "Front.ts"), "wb").write(b"x" * 1000)
        ids = [c["id"] for c in self.app.shows_view()]
        self.assertIn("20261124-212149", ids)                                          # old, still on the Pi: stays

    def test_the_archive_lists_the_phone_angles_as_well_as_the_pi_files(self):
        """2026-12-02 (the owner): the archive showed only the USB camera mp4s, none of the phone angles."""
        self._auto_setup(archive=True)
        self.app.auto_send_tick(); self._wait_send()
        card = self.app.shows_view()[0]
        self.assertEqual("done", card["state"])
        arch = self.app.files_view(fresh=True)["archive"]
        files = {f for a in arch for f in a["files"]}
        self.assertTrue(any(f.endswith("\u00b7 VS_20261124_212152.mp4") for f in files)); self.assertTrue(any(f.endswith("\u00b7 Front.ts") for f in files))

    def test_an_old_set_that_finishes_moving_enters_the_archive_instead_of_vanishing(self):
        self._auto_setup(archive=True)
        for i in range(10):
            d = os.path.join(self.rec_root, f"202612{i + 1:02d}-100000"); os.makedirs(d)
            open(os.path.join(d, "Front.ts"), "wb").write(b"x" * 1000)
        for _ in range(12):                                                         # newest first (2026-12-12): the old set is the last to go
            if not self.app.auto_send_tick(): break
            self._wait_send()
        fv = self.app.files_view(fresh=True)
        self.assertNotIn("20261124-212149", [c["id"] for c in fv["shows"]])
        self.assertIn("20261124-212149", [a["id"] for a in fv["archive"]])

    def _sparse(self, path, nbytes):
        with open(path, "wb") as fh:
            fh.seek(nbytes - 1); fh.write(b"\0")

    def test_a_show_card_carries_the_length_of_the_set_the_longest_of_its_files(self):
        """2026-11-30 (the owner): the length sits by the title so it shows folded; every source should be the same length."""
        show = self._auto_setup(archive=True)
        os.makedirs(os.path.join(show, "20261124-212149 Audio"))
        for ch in (1, 2):
            self._sparse(os.path.join(show, "20261124-212149 Audio", f"Ch{ch:02d}.wav"), 44 + 144000 * 90)       # 90 s of 48 kHz 24-bit mono
        lens = {"Front.ts": 92.0, "VS_20261124_212152.mp4": 91.0}
        self.app.probe_len = lambda path: lens.get(os.path.basename(path))
        card = self.app.shows_view()[0]
        self.assertEqual(92.0, card["length_s"]); self.assertFalse(card["lengths_differ"])
        self.assertEqual({92.0, 91.0}, {v["dur_s"] for v in card["video"]})
        self.assertAlmostEqual(90.0, card["audio"]["length_s"], places=2)

    def test_a_source_much_shorter_than_the_rest_is_flagged_but_a_guest_never_is(self):
        show = self._auto_setup(archive=True)
        lens = {"Front.ts": 120.0, "VS_20261124_212152.mp4": 60.0}
        self.app.probe_len = lambda path: lens.get(os.path.basename(path))
        self.assertTrue(self.app.shows_view()[0]["lengths_differ"])                   # a phone that recorded half the show
        lens["VS_20261124_212152.mp4"] = 115.0
        open(os.path.join(show, "guest-ab12.ts"), "wb").write(b"g" * 1000); lens["guest-ab12.ts"] = 20.0
        self.assertFalse(self.app.shows_view()[0]["lengths_differ"])                  # 5 s apart is fine; a guest visit is shorter by nature

    def test_the_sets_own_start_and_stop_give_a_length_when_no_file_can_be_measured(self):
        self._auto_setup(archive=True)
        self.app.probe_len = lambda path: None
        self.app.s.setdefault("sets", {})["20261124-212149"] = {"start": 1000.0, "stop": 1112.0, "band": "", "where": ""}
        self.assertEqual(112.0, self.app.shows_view()[0]["length_s"])

    def test_measuring_is_remembered_and_never_more_than_a_few_files_per_refresh(self):
        show = self._auto_setup(archive=True)
        calls = []
        self.app.probe_len = None                                                      # the real one: patched below at its ffprobe call
        self.app._probe_ffprobe = lambda path: (calls.append(path) or 10.0)
        old = time.time() - 3600
        for dp, _, fn in os.walk(os.path.dirname(self.rec_root)):
            for n in fn:
                os.utime(os.path.join(dp, n), (old, old))                                  # files that are no longer growing
        self.app.shows_view(); n = len(calls)
        self.app.shows_view()
        self.assertGreater(n, 0)
        self.assertEqual(n, len(calls))                                                 # the second look measured nothing again
        self.assertLessEqual(n, 4)

    def test_a_show_that_is_all_on_computer_is_kept_in_the_archive_with_its_file_names_after_the_files_move_on(self):
        """2026-11-30 (the owner): once a set is on the 2TB it leaves the list; the archive only tracks which sets we did and their file names."""
        show = self._auto_setup(archive=True)
        os.makedirs(os.path.join(show, "20261124-212149 Audio"))
        for ch in (1, 2):
            open(os.path.join(show, "20261124-212149 Audio", f"Ch{ch:02d}.wav"), "wb").write(b"w" * 1000)
        self.assertEqual([], self.app.files_view(fresh=True)["archive"])                           # not on Computer yet: not archived
        self.app.auto_send_tick(); self._wait_send()
        [a] = self.app.files_view(fresh=True)["archive"]
        self.assertEqual("20261124-212149", a["id"]); self.assertEqual(2, a["channels"])
        self.assertTrue(any(f.endswith("\u00b7 Front.ts") for f in a["files"])); self.assertTrue(any(f.endswith(".mp4") for f in a["files"]))
        self.assertFalse(os.path.exists(os.path.join(show, "Front.ts")))                 # the Pi let go of it, the archive remembers it
        self.assertEqual(1, len(self.app.files_view(fresh=True)["archive"]))
        self.assertIn("20261124-212149", self.app.s["archive"])                          # saved with the settings, so a restart keeps it

    def test_the_archive_keeps_a_show_the_cards_no_longer_list(self):
        self.app.s["archive"] = {"20260101-100000": {"id": "20260101-100000", "title": "Old set", "when": "Thu 1 Jan", "length_s": 60.0, "files": ["a.mp4"], "channels": 0}}
        self.assertEqual(["Old set"], [x["title"] for x in self.app.files_view(fresh=True)["archive"]])

    def test_a_show_still_on_a_phone_is_never_archived(self):
        self._auto_setup(archive=True)
        self.app.report(rep("a", recording=False, files=[{"id": 9, "name": "VS_20261124_212151.mp4", "size": 30_000_000, "t": 1}]), "1.2.3.4")
        self.assertEqual([], self.app.files_view(fresh=True)["archive"])

    # --- 2026-11-30 (the owner): Delete set -------------------------------------------------------------------------------------------
    SET = "20261124-212149"

    def _phone_with_files(self, *names):
        files = [{"id": 100 + i, "name": n, "size": 30_000_000, "t": 1} for i, n in enumerate(names)]
        return self.app.report(rep("a", recording=False, files=files), "1.2.3.4")

    def test_delete_set_moves_the_pis_files_to_the_trash_and_the_set_leaves_every_list(self):
        show = self._auto_setup(archive=False)
        self.app.s["archive"][self.SET] = {"id": self.SET, "title": "x", "when": "", "length_s": None, "files": [], "channels": 0}
        r = self.app.delete_set(self.SET)
        self.assertFalse(os.path.exists(os.path.join(show, "Front.ts"))); self.assertFalse(os.path.exists(self.vid))
        self.assertEqual([self.SET], [e["show"] for e in self.app.trash.entries()])
        self.assertEqual(2, r["trashed"])
        self.assertNotIn(self.SET, [c["id"] for c in self.app.shows_view()])
        self.assertNotIn(self.SET, [x["id"] for x in self.app.files_view(fresh=True)["archive"]])
        self.assertNotIn(self.SET, self.app._shows_on_drive())                          # no empty folder is left to list
        self.assertTrue(os.path.isdir(os.path.dirname(self.rec_root)))

    def test_delete_set_never_touches_what_is_on_computer(self):
        self._auto_setup(archive=True)
        self.app.auto_send_tick(); self._wait_send()
        landed = self._landed(); self.assertTrue(landed)
        self.app.delete_set(self.SET)
        self.assertEqual(landed, self._landed())

    def test_delete_set_is_refused_while_that_show_is_recording(self):
        self._auto_setup(archive=True)
        self.app._show_t0 = autosend_start(self.SET); self.app.s["show"] = True
        with self.assertRaises(ValueError):
            self.app.delete_set(self.SET)

    def test_an_online_phone_is_told_to_delete_that_sets_files_and_nothing_else(self):
        self._auto_setup(archive=True)
        self._phone_with_files("VS_20261124_212151.mp4", "VS_20261124_230000.mp4")      # the second is hours after the set
        self.app.delete_set(self.SET)
        cmds = self.app.report(rep("a", recording=False, files=[{"id": 100, "name": "VS_20261124_212151.mp4", "size": 30_000_000, "t": 1},
                                                                 {"id": 101, "name": "VS_20261124_230000.mp4", "size": 30_000_000, "t": 1}]), "1.2.3.4")["commands"]
        dels = [(c["id"], c["force"]) for c in cmds if c["cmd"] == "delete"]
        self.assertEqual([("100", "1")], dels)

    def test_a_phone_that_comes_back_later_is_cleaned_quietly_and_the_set_shows_nowhere(self):
        self._auto_setup(archive=True)
        self.app.delete_set(self.SET)                                                    # the phone is not here
        self.assertEqual([], [c["id"] for c in self.app.shows_view() if c["id"] == self.SET])
        cmds = self._phone_with_files("VS_20261124_212151.mp4")["commands"]
        self.assertEqual(["100"], [c["id"] for c in cmds if c["cmd"] == "delete"])
        view = self.app.files_view(fresh=True)
        self.assertFalse([c for c in view["shows"] if c["id"].startswith("Other")])    # and it does not turn up as 'Phone videos from no set'
        self.assertNotIn(self.SET, [c["id"] for c in view["shows"]])

    def test_files_of_a_deleted_set_are_never_copied_from_a_phone(self):
        self._auto_setup(archive=True)
        self.app.delete_set(self.SET)
        self.app.s["sync_until"] = 1e12
        self.assertEqual(0, self.app._gate("a", {"name": "VS_20261124_212151.mp4"}))
        self.assertNotEqual(0, self.app._gate("a", {"name": "VS_20261124_230500.mp4"}))   # a later file is not touched by it

    def test_a_deleted_sets_window_ends_with_the_set_not_three_hours_later(self):
        self._auto_setup(archive=True)
        self.app.s.setdefault("sets", {})[self.SET] = {"start": autosend_start(self.SET), "stop": autosend_start(self.SET) + 600, "band": "", "where": ""}
        self.app.delete_set(self.SET)
        tb = self.app.s["deleted_sets"][self.SET]
        self.assertEqual(autosend_start(self.SET) - 120, tb["from"]); self.assertEqual(autosend_start(self.SET) + 600 + 300, tb["to"])

    def test_undo_puts_the_pis_files_back_and_stops_the_phones_being_cleaned(self):
        show = self._auto_setup(archive=False)
        self.app.delete_set(self.SET)
        self.assertEqual("", self.app.undo_delete_set(self.SET))
        self.assertTrue(os.path.exists(os.path.join(show, "Front.ts"))); self.assertTrue(os.path.exists(self.vid))
        self.assertNotIn(self.SET, self.app.s.get("deleted_sets", {}))
        self.assertEqual([], [c for c in self._phone_with_files("VS_20261124_212151.mp4")["commands"] if c["cmd"] == "delete"])
        self.assertIn(self.SET, [c["id"] for c in self.app.shows_view()])

    def test_the_files_sheet_lists_recent_deletes_with_their_undo_time(self):
        self._auto_setup(archive=False)
        self.app.delete_set(self.SET)
        [d] = self.app.files_view(fresh=True)["deleted"]
        self.assertEqual(self.SET, d["show"]); self.assertEqual(2, d["count"]); self.assertAlmostEqual(24 * 3600, d["expires_in_s"], delta=5)

    def test_the_preview_names_what_is_not_on_computer_yet(self):
        self._auto_setup(archive=True)
        self._phone_with_files("VS_20261124_212151.mp4")
        p = self.app.delete_preview(self.SET)
        self.assertEqual(2, p["pi_files"]); self.assertEqual(1, p["phone_files"])
        self.assertTrue({"Front.ts", "VS_20261124_212151.mp4"} <= {x["name"] for x in p["not_copied"]})
        self.app.auto_send_tick(); self._wait_send()
        self.assertEqual([], [x for x in self.app.delete_preview(self.SET)["not_copied"] if x["name"] in ("Front.ts", "VS_20261124_212152.mp4")])

    def test_old_tombstones_expire_but_a_fresh_one_does_not(self):
        self.app.s["deleted_sets"] = {"20260101-100000": {"from": 0, "to": 1, "t": self.t[0] - 181 * 86400, "title": "old"},
                                      "20261124-212149": {"from": 0, "to": 1, "t": self.t[0] - 5 * 86400, "title": "new"}}
        self.app.expire_tombstones()
        self.assertEqual(["20261124-212149"], list(self.app.s["deleted_sets"]))

    # --- 2026-11-30: the reminder list survives a restart and a phone that stays away ------------------------------------------------
    def _restarted(self):
        """The Pi's service starts again: same settings file, a registry that has heard from no phone yet."""
        return App(self.path, self.eng, Registry(now=lambda: self.t[0]), self.audio, assets_dir=os.path.join(self.dir, "assets"),
                   now=lambda: self.t[0], srt_base=9000)

    def test_a_phone_that_has_not_checked_in_since_a_restart_still_keeps_its_show_on_the_list(self):
        """the owner: the list reminds him of every show with ANY file still on a phone or the Pi. The registry is only in memory."""
        self._auto_setup(archive=True)
        self._phone_with_files("VS_20261124_212151.mp4")
        app2 = self._restarted()
        app2.engine.recorder = self.app.engine.recorder
        self.assertEqual([], app2.registry.ids())                                       # nobody has reported yet
        items = [x for x in app2._phone_items() if x["name"] == "VS_20261124_212151.mp4"]
        self.assertEqual(1, len(items)); self.assertTrue(items[0]["away"]); self.assertEqual("a", items[0]["pid"])
        card = next(c for c in app2.shows_view() if c["id"] == self.SET)
        self.assertTrue(any(v["phone"] and v["name"] == "VS_20261124_212151.mp4" for v in card["video"]))
        self.assertEqual("on_phones", card["status"])                                   # and it is not 'done': a file is still out there

    def test_a_file_that_left_the_phone_leaves_the_ledger(self):
        self._phone_with_files("VS_20261124_212151.mp4", "VS_20261124_212152.mp4")
        self.assertEqual(2, len(self.app.s["ledger"]["a"]["files"]))
        self._phone_with_files("VS_20261124_212152.mp4")                                 # the first was deleted or copied and verified
        self.assertEqual(["VS_20261124_212152.mp4"], [f["name"] for f in self.app.s["ledger"]["a"]["files"].values()])
        self.app.report(rep("a", recording=False, files=[]), "1.2.3.4")
        self.assertNotIn("a", self.app.s["ledger"])

    def test_the_ledger_is_saved_only_when_it_changes_and_never_holds_a_deleted_sets_files(self):
        saves = []; real = self.app._save
        self.app._save = lambda *a, **k: (saves.append(1), real(*a, **k))[1]
        self._phone_with_files("VS_20261124_212151.mp4"); n = len(saves)
        self._phone_with_files("VS_20261124_212151.mp4"); self._phone_with_files("VS_20261124_212151.mp4")
        self.assertEqual(n, len(saves))
        self.app.s["deleted_sets"] = {self.SET: {"from": autosend_start(self.SET) - 120, "to": autosend_start(self.SET) + 900, "t": 1.0, "title": "x"}}
        self._phone_with_files("VS_20261124_212151.mp4")
        self.assertNotIn("a", self.app.s["ledger"])

    def test_forgetting_a_phone_drops_its_ledger_too(self):
        self._phone_with_files("VS_20261124_212151.mp4")
        self.t[0] += 10 ** 6                                                              # long gone
        self.assertTrue(self.app.forget_angle("a"))
        self.assertNotIn("a", self.app.s.get("ledger", {}))

    # --- 2026-11-30 review fixes ---------------------------------------------------------------------------------------------------
    def test_delete_set_queues_nothing_for_a_phone_that_is_away_so_nothing_arrives_in_a_later_show(self):
        self._auto_setup(archive=True)
        self._phone_with_files("VS_20261124_212151.mp4")
        self.t[0] += 600                                                                  # the phone leaves the Wi-Fi
        self.app.delete_set(self.SET)
        self.assertEqual([], [c for c in self.app.registry.take("a") if c.get("cmd") == "delete"])     # nothing waits in the queue
        self.assertEqual(["100"], [c["id"] for c in self._phone_with_files("VS_20261124_212151.mp4")["commands"] if c["cmd"] == "delete"])   # it is told when it is back

    def test_a_phone_low_on_room_still_does_not_copy_a_deleted_sets_files(self):
        self._auto_setup(archive=True)
        self.app.delete_set(self.SET)
        x = {"name": "VS_20261124_212151.mp4", "id": 1, "size": 10, "t": 1}
        self.app.collector.blocked = lambda pid, f: bool(self.app._tombstoned(f))
        self.app.report(rep("a", recording=False, battery_pct=90, storage_minutes_left=5, files=[x]), "1.2.3.4")
        self.assertFalse(self.app.collector._allowed("a", x))                             # 'roomy enough' must not override a deleted set

    def test_delete_set_refuses_what_is_not_a_real_set_or_has_no_drive(self):
        self._auto_setup(archive=True)
        for bad in ("Other 2026-11-24", "nonsense", "../x"):
            with self.assertRaises(ValueError):
                self.app.delete_set(bad)
        self.assertNotIn("Other 2026-11-24", self.app.s.get("deleted_sets", {}))
        self.app.engine.recorder = type("R", (), {"root": ""})()
        with self.assertRaises(ValueError):
            self.app.delete_set(self.SET)                                                  # no drive: not hidden, not tombstoned
        self.assertEqual({}, self.app.s.get("deleted_sets", {}))

    def test_a_stale_show_ending_does_not_count_every_phone_as_having_missed_it(self):
        self.app.report(rep("a", recording=False), "1.2.3.4")
        self.app.s["show"] = True; self.app.s["show_started"] = self.t[0] - 7200; self.app.s["alive_at"] = self.t[0] - 3600
        self.app.resume_after_restart()
        self.assertEqual(0, self.app.s["angles"]["a"].get("missed_shows", 0))

    def test_the_last_seen_time_never_predates_the_start_of_the_show_it_belongs_to(self):
        self.app.s["show"] = True; self.app.s["show_started"] = self.t[0] - 5; self.app.s["alive_at"] = self.t[0] - 7200   # the PREVIOUS show's heartbeat
        self.assertEqual("resumed", self.app.resume_after_restart())

    def test_a_phone_forgotten_after_missed_shows_leaves_the_ledger_too(self):
        self._phone_with_files("VS_20261124_212151.mp4")
        self.app._drop_guest("a")
        self.assertNotIn("a", self.app.s.get("ledger", {}))

    def test_a_growing_file_and_the_show_being_recorded_are_not_measured_and_the_cache_is_capped(self):
        show = self._auto_setup(archive=True)
        calls = []; self.app._probe_ffprobe = lambda path: (calls.append(path) or 10.0)
        fresh = os.path.join(show, "Front.ts")                                             # modified just now: still growing
        old = time.time() - 3600
        os.utime(self.vid, (old, old))
        self.app.shows_view()
        self.assertNotIn(fresh, calls); self.assertIn(self.vid, calls)
        calls.clear(); self.app.s["show"] = True; self.app._show_t0 = autosend_start(self.SET)
        self.app._len_cache.clear(); self.app.shows_view()
        self.assertEqual([], calls)                                                        # the show being recorded is never probed
        self.app._len_cache.update({("p%d" % i, 1, 1): 1.0 for i in range(2000)})
        extra = self.vid.replace("212152", "212199"); open(extra, "wb").write(b"v" * 10); os.utime(extra, (old, old))
        self.app._probes_left = 1; self.app._length_of(extra)                               # a NEW measurement is what trims the cache
        self.assertLessEqual(len(self.app._len_cache), self.app.LEN_CACHE_MAX)

    def test_the_audio_length_adds_up_the_parts_of_a_channel_after_a_resume_or_a_rotation(self):
        show = self._auto_setup(archive=True)
        a = os.path.join(show, "20261124-212149 Audio"); os.makedirs(a)
        for n in ("Ch01.wav", "Ch01-r2.wav", "Ch01-3.wav"):
            self._sparse(os.path.join(a, n), 44 + 144000 * 30)
        self.app.probe_len = lambda path: None
        self.assertAlmostEqual(90.0, self.app.shows_view()[0]["audio"]["length_s"], places=1)

    # --- 2026-11-30: Stop on a send must stick -------------------------------------------------------------------------------------
    def test_cancelling_a_send_holds_that_show_so_the_automatic_send_does_not_restart_it(self):
        """The Pi's automatic send rescanned within seconds and sent the show I had just stopped: all 15.6 GB went anyway."""
        self._auto_setup(archive=True)
        self.app._send = {"running": True, "show": self.SET}
        self.app.stop_send()
        self.assertEqual([self.SET], self.app.s["send_hold"])
        self.app._send = {"running": False, "show": self.SET}
        self.assertFalse(self.app.auto_send_tick())
        self.assertEqual(set(), self._landed())                                          # nothing was sent behind the stop
        self.assertTrue(next(c for c in self.app.shows_view() if c["id"] == self.SET)["send_held"])

    def test_a_send_you_start_prioritize_or_start_syncing_lift_the_hold_but_only_for_what_you_asked(self):
        self._auto_setup(archive=True)
        self.app.s["send_hold"] = [self.SET, "20250101-000000"]
        self.app.sync(first=self.SET)
        self.assertEqual(["20250101-000000"], self.app.s["send_hold"])                   # Prioritize: just that show
        self.app.s["send_hold"] = [self.SET, "20250101-000000"]
        self.app.sync(all=True)
        self.assertEqual([], self.app.s["send_hold"])                                    # Start syncing: everything
        self.app.s["send_hold"] = [self.SET, "20250101-000000"]
        self.app.send_show(self.SET); self._wait_send()
        self.assertEqual(["20250101-000000"], self.app.s["send_hold"])                   # the Send button

    def test_stopping_when_nothing_is_sending_holds_nothing_and_the_automatic_send_itself_never_lifts_a_hold(self):
        self.app.stop_send()
        self.assertEqual([], self.app.s["send_hold"])
        self._auto_setup(archive=True)
        self.app.s["send_hold"] = [self.SET]
        self.assertFalse(self.app.auto_send_tick()); self.assertEqual([self.SET], self.app.s["send_hold"])

    def test_deleting_a_set_drops_its_hold(self):
        self._auto_setup(archive=True)
        self.app.s["send_hold"] = [self.SET]
        self.app.delete_set(self.SET)
        self.assertEqual([], self.app.s["send_hold"])

    def test_a_phone_file_that_went_straight_to_the_mac_shows_in_its_show_card(self):
        """2026-11-24: the Moto sent five files straight to the 2TB; the cards only knew the Pi's drive."""
        show = self._auto_setup(archive=True)
        self.app.collector.verified("moto", 5, "VS_20261124_212150.mp4", 1_050_000_000, "a" * 64,
                                    "/Volumes/2TB Storage/video_streamer/inbox/moto/VS_20261124_212150.mp4", kind="mac", archive=True)
        self.app.s["angles"]["moto"] = {"name": "Moto G", "port": 9105}
        card = self.app.shows_view()[0]
        moto = [v for v in card["video"] if v["name"] == "VS_20261124_212150.mp4"]
        self.assertEqual([("Moto G", "2tb", False)], [(v["source"], v["mac"], v["pi"]) for v in moto])

    def test_a_card_says_macs_disk_or_2tb_from_the_drive_that_holds_each_file(self):
        show = self._auto_setup(archive=True)
        self.helper.label = "Mac disk"
        self.app.auto_send_tick(); self._wait_send()
        card = self.app.shows_view()[0]
        self.assertTrue(all(v["mac"] == "mac" and not v["pi"] for v in card["video"]))    # cleared from the Pi, and it says Mac's disk
        self.assertEqual("on_mac", card["status"])

    def test_a_snooze_for_an_unknown_phone_or_prompt_is_ignored(self):
        self.app.snooze_need("nobody", "storage"); self.app.snooze_need("a", "bogus")
        self.assertEqual(set(), self.app._snoozed)

    def test_sending_is_refused_during_a_show_or_without_a_ready_helper_or_with_a_path(self):
        self._send_setup()
        self.app.start_show()
        with self.assertRaises(ValueError): self.app.send_show("show1")
        self.app.stop_show()
        with self.assertRaises(ValueError): self.app.send_show("../etc")
        self.app.targets.pop("mac")
        with self.assertRaises(ValueError): self.app.send_show("show1")
        self.assertFalse(self.app.state()["sending"]["can"])

    # --- what needs a hand: copy prompts for a phone short on storage, plug-in reminders for a low battery -------------------------
    def _need(self, kind, pid="a"):
        return next((n for n in self.app.state()["needs"] if n["id"] == pid and n["kind"] == kind), None)

    def test_a_phone_short_on_storage_gets_a_copy_prompt_when_a_destination_is_ready(self):
        self.app.mac = self._Mac()
        self.app.report(rep("a", recording=False, streaming=False, free_gb=1.0, files=self._files(1, 2)), "1.2.3.4")
        n = self._need("storage")
        self.assertEqual("collect", n["action"]); self.assertTrue(n["name"])
        self.assertEqual(1, len(self.app.report(rep("a", recording=False, streaming=False, free_gb=1.0, files=self._files(1, 2)), "1.2.3.4")["collect"]))   # it copies by itself

    def test_answering_yes_to_the_prompt_is_the_ordinary_collect_button(self):
        self.app.mac = self._Mac()
        self.app.report(rep("a", recording=False, streaming=False, free_gb=1.0, files=self._files(1)), "1.2.3.4")
        self.app.collect("a")
        self.assertEqual(1, len(self.app.report(rep("a", recording=False, streaming=False, free_gb=1.0, files=self._files(1)), "1.2.3.4")["collect"]))

    def test_without_a_destination_the_prompt_offers_no_button(self):
        self.app.report(rep("a", recording=False, streaming=False, free_gb=1.0, files=self._files(1)), "1.2.3.4")
        n = self._need("storage"); self.assertIsNone(n["action"]); self.assertIn("no destination", n["text"])

    def test_a_low_battery_that_is_not_charging_is_a_plug_in_reminder(self):
        self.app.report(rep("a", battery_pct=18, charging=False), "1.2.3.4")
        self.assertIn("plug", self._need("charge")["text"].lower())

    def test_not_now_hides_a_prompt_until_the_next_show_or_the_phone_reconnects(self):
        self.app.mac = self._Mac()
        self.app.report(rep("a", recording=False, streaming=False, free_gb=1.0, files=self._files(1)), "1.2.3.4")
        self.app.snooze_need("a", "storage")
        self.assertIsNone(self._need("storage"))
        self.app.report(rep("a", recording=False, streaming=False, free_gb=1.0, files=self._files(1)), "1.2.3.4")
        self.assertIsNone(self._need("storage"))                      # still hidden on the next report
        self.app.start_show(); self.app.stop_show()
        self.app.report(rep("a", recording=False, streaming=False, free_gb=1.0, files=self._files(1)), "1.2.3.4")
        self.assertIsNotNone(self._need("storage"))                   # a new show brings it back

    def test_state_carries_the_badge_numbers(self):
        self.app.report(rep("a", recording=False, files=self._files(1, 2)), "1.2.3.4")
        self.assertEqual(2, self.app.state()["storage"]["unsafe_files"])

    def test_mac_address_is_validated_saved_and_its_key_never_shown(self):
        self.assertIsNone(self.app.state()["mac"])
        for bad in ("ftp://x", "http://", "javascript:alert(1)", "http://a b", "http://x/../y", "192.168.1.1"):
            with self.assertRaises(ValueError): self.app.set_mac(bad, "k")
        self.app.set_mac("http://192.168.68.5:9300/", "secretkey")
        self.assertEqual("http://192.168.68.5:9300", self.app.state()["mac"]["url"])
        self.assertNotIn("secretkey", json.dumps(self.app.state()))
        again = App(self.app.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.app.assets_dir)
        self.assertEqual("http://192.168.68.5:9300", again.state()["mac"]["url"])
        self.app.set_mac("")                                                       # forget the Mac
        self.assertIsNone(self.app.state()["mac"])

    def test_mac_hello_sets_up_a_mac_and_finds_it_again_after_its_address_changes(self):
        with self.assertRaises(ValueError): self.app.mac_hello("k", ["8.8.8.8"], 9300)            # no usable address
        with self.assertRaises(ValueError): self.app.mac_hello("", ["192.168.8.207"], 9300)       # no key
        r = self.app.mac_hello("k1", ["192.168.68.51", "192.168.8.207"], 9300, "192.168.8.207")
        self.assertTrue(r["set"]); self.assertIn("192.168.", self.app.state()["mac"]["url"])
        link = self.app.targets["mac"]
        self.app.mac_hello("k1", ["192.168.8.99"], 9300)                                          # the Mac's address changed
        self.assertEqual("192.168.8.99", link.ips[0])
        self.assertIn("192.168.8.99", self.app.s["mac_ips"])
        link.info, link.ok_at = {"ready": True}, link.now()                                       # it answers now
        r = self.app.mac_hello("other", ["192.168.8.5"], 9300)                                    # another key never replaces a Mac that answers
        self.assertFalse(r["set"]); self.assertNotIn("192.168.8.5", link.ips)

    def test_pin_rules(self):
        self.assertFalse(self.app.state()["pin_set"])
        self.assertFalse(self.app.pin_ok("1234"))
        for bad in ("", "12", "abcd", "123456789", None):
            with self.assertRaises(ValueError): self.app.pin_set(bad)
        self.app.pin_set("1234")
        self.assertTrue(self.app.pin_ok("1234")); self.assertFalse(self.app.pin_ok("1235"))
        with self.assertRaises(PermissionError): self.app.pin_set("5678", old="0000")
        self.app.pin_set("5678", old="1234"); self.assertTrue(self.app.pin_ok("5678"))
        tok = self.app.pin_token()
        self.assertTrue(self.app.token_ok(tok)); self.assertFalse(self.app.token_ok("x"))
        self.app.pin_set("1111", old="5678"); self.assertFalse(self.app.token_ok(tok))   # a new PIN forgets old iPads

    def test_pin_survives_a_restart_and_is_never_stored_in_plain(self):
        self.app.pin_set("1234")
        raw = open(self.app.path).read()
        self.assertNotIn("1234", raw)
        again = App(self.app.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.app.assets_dir)
        self.assertTrue(again.pin_ok("1234"))

    def test_recordings_are_kept_by_default(self):
        self.app.start_show(); self._cmds("a")
        self.app.stop_show(); self._cmds("a", recording=True)
        self.assertEqual([], self._cmds("a", recording=False))

    def test_delete_button_purges_every_phone(self):
        self._cmds("a"); self._cmds("b")
        self.app.purge_recordings()
        self.assertEqual(["purge"], self._cmds("a", recording=True))      # at once: the phone never deletes the file it is writing
        self.assertEqual(["purge"], self._cmds("b", recording=False))

    def test_server_never_sends_stop_recording_by_itself(self):
        self.app.set_output("neither")
        for mode in ("record_stream", "record", "idle"):
            self.app.set_angle("a", {"phone_mode": mode})
            reply = self.app.report(rep("a"), "1.2.3.4")
            self.assertNotIn("rec_stop", [c["cmd"] for c in reply["commands"]])
        self.app.set_angle("a", {"enabled": False})
        self.assertEqual(self.app.report(rep("a"), "1.2.3.4")["commands"], [])

    def test_iPad_command_is_delivered_once_via_the_reply(self):
        self.app.report(rep("a"), "1.2.3.4")
        self.app.command("a", {"cmd": "snapshot"})
        self.assertEqual([c["cmd"] for c in self.app.report(rep("a"), "1.2.3.4")["commands"]], ["snapshot"])
        self.assertEqual(self.app.report(rep("a"), "1.2.3.4")["commands"], [])

    def cmds(self, **kw):
        return [c["cmd"] for c in self.app.report(rep("a", **kw), "1.2.3.4")["commands"] if c["cmd"] != "level"]

    def test_start_show_sets_the_level_on_every_phone_once(self):
        """the owner: "Set level ... needs to be done automatically when we Start show"."""
        raw = lambda pid: [c["cmd"] for c in self.app.report(rep(pid), "1.2.3.4")["commands"]]
        self.assertNotIn("level", raw("a"))                                         # not before the show
        self.app.start_show()
        self.assertIn("level", raw("a"))
        self.assertNotIn("level", raw("a"))                                         # once
        self.assertIn("level", raw("late"))                                         # a phone joining mid-show gets it too
        self.app.stop_show(); self.app.start_show()
        self.assertIn("level", raw("a"))                                            # and again at the next show

    def test_before_the_show_nothing_is_started_and_no_recording_nag(self):
        self.assertEqual(self.cmds(recording=False, streaming=False), [])
        self.assertEqual(self.app.state()["angles"][0]["phone"]["alerts"], [])

    def test_starting_the_show_starts_every_phone_and_a_late_phone_right_away(self):
        self.app.report(rep("a", recording=False), "1.2.3.4")
        self.app.start_show()
        self.assertEqual(self.cmds(recording=False), ["rec_start"])
        self.t[0] += 11
        self.assertEqual([c["cmd"] for c in self.app.report(rep("late", recording=False), "1.2.3.4")["commands"]], ["level", "rec_start"])

    def test_show_does_not_spam_start_and_skips_recording_phones_and_idle_ones(self):
        self.app.start_show()
        self.assertEqual(self.cmds(recording=True), [])
        self.assertEqual(self.cmds(recording=False), ["rec_start"])
        self.assertEqual(self.cmds(recording=False), [])                      # throttled

    def test_stopping_the_show_stops_all_phones_once(self):
        self.app.report(rep("a"), "1.2.3.4"); self.app.report(rep("b"), "1.2.3.4")
        self.app.start_show(); self.app.stop_show()
        self.assertFalse(self.app.state()["show"])
        self.assertEqual(self.cmds(), ["rec_stop"])
        self.assertEqual(self.cmds(), [])
        self.assertNotIn("rec_start", self.cmds(recording=False))             # and it does not restart

    def test_every_reply_says_whether_the_pi_wants_this_phone_recording(self):
        rec = lambda **kw: self.app.report(rep("a", **kw), "1.2.3.4")["record"]
        self.assertFalse(rec())
        self.app.start_show()
        self.assertTrue(rec(recording=False)); self.assertTrue(rec(recording=False))   # a state, not a one-shot: never throttled
        self.app.set_angle("a", {"phone_mode": "idle"}); self.assertTrue(rec())    # 0.18: old modes are ignored
        self.app.set_angle("a", {"enabled": False}); self.assertTrue(rec())        # kept out of the stream: still records
        self.app.set_angle("a", {"enabled": True}); self.app.stop_show()
        self.assertFalse(rec())

    def test_a_phone_kept_out_of_the_stream_is_told_to_record_only_and_not_to_stream(self):
        """2026-11-25: the Moto drops 4K frames while its always-on 1080p stream encoder runs. "Keep out of the Stream" now also
        tells the phone to leave that second path out; it keeps recording its 4K file."""
        reply = lambda **kw: self.app.report(rep("a", **kw), "1.2.3.4")
        self.app.start_show()
        r = reply(recording=False)
        self.assertFalse(r["record_only"])
        self.app.set_angle("a", {"enabled": False})
        r = reply(recording=False)
        self.assertTrue(r["record_only"]); self.assertFalse(r["stream"]); self.assertTrue(r["record"])
        self.app.set_angle("a", {"enabled": True})
        self.assertFalse(reply(recording=False)["record_only"])

    def test_a_phone_has_three_stream_modes_and_or_means_stream_when_only_streaming(self):
        reply = lambda: self.app.report(rep("a", recording=False), "1.2.3.4")
        self.app.set_mode("stream"); reply()
        self.app.set_angle("a", {"stream_mode": "either"})
        self.assertFalse(reply()["record_only"])                    # streaming only: it streams
        self.assertNotIn("a", self.app._kept_out())
        self.app.set_mode("record")
        self.assertTrue(reply()["record_only"])                     # the show records: this phone only records
        self.assertIn("a", self.app._kept_out())                    # auto and smart leave it alone
        self.app.set_angle("a", {"stream_mode": "record_only"})
        self.assertFalse(self.app.s["angles"]["a"]["enabled"])
        self.app.set_mode("stream")
        self.assertTrue(reply()["record_only"])
        self.app.set_angle("a", {"stream_mode": "both"})
        self.assertTrue(self.app.s["angles"]["a"]["enabled"]); self.assertFalse(reply()["record_only"])
        with self.assertRaises(ValueError): self.app.set_angle("a", {"stream_mode": "party"})

    def test_a_stuttering_phone_gets_an_amber_alert_on_its_card(self):
        self.app.report(rep("a"), "1.2.3.4")
        card = lambda: [x for x in self.app.state()["angles"] if x["id"] == "a"][0]["phone"]["alerts"]
        self.assertNotIn("stutter", [x["kind"] for x in card()])
        self.eng.status = lambda: {"current": None, "live": [], "output": "x", "stutter": ["a"]}
        al = [x for x in card() if x["kind"] == "stutter"]
        self.assertEqual(1, len(al)); self.assertEqual("warn", al[0]["level"])

    def test_phones_that_follow_record_get_no_rec_commands(self):
        self.app.report(rep("a"), "1.2.3.4")
        self.app.start_show(); self.app.stop_show()
        self.assertEqual(self.cmds(follows_record=True), [])                    # the queued rec_stop is not sent ...
        self.app.start_show(); self.t[0] += 10
        self.assertEqual(self.cmds(recording=False, follows_record=True), [])  # ... nor the start nag

    def test_a_restarted_pi_with_the_show_on_wants_a_returning_phone_recording(self):
        self.app.start_show()
        app2 = App(self.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir, now=lambda: 0)
        self.assertTrue(app2.report(rep("a", recording=True, follows_record=True), "1.2.3.4")["record"])

    def test_poll_wakes_the_moment_the_show_starts(self):
        self.app.poll(rep("a", streaming=False, recording=False), "1.2.3.4", wait=0.01)
        out = {}
        def waiter():
            t0 = time.monotonic(); out["r"] = self.app.poll(rep("a", streaming=False, recording=False), "1.2.3.4", wait=3.0)
            out["dt"] = time.monotonic() - t0
        th = threading.Thread(target=waiter); th.start()
        time.sleep(0.15)
        self.app.start_show()
        th.join(4)
        self.assertTrue(out["r"]["record"]); self.assertLess(out["dt"], 1.0)

    def test_state_says_whether_the_webrtc_preview_exists(self):
        self.assertFalse(self.app.state()["webrtc"])
        self.eng.sinks = {"webrtc": object()}
        self.assertTrue(self.app.state()["webrtc"])

    def test_show_state_survives_a_restart(self):
        self.app.start_show()
        app2 = App(self.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir, now=lambda: 0)
        self.assertTrue(app2.state()["show"])

    def test_unknown_command_is_rejected(self):
        with self.assertRaises(ValueError):
            self.app.command("a", {"cmd": "format_phone"})

    def live(self, *pids):
        """Show on, HDMI out, these phones reporting."""
        self.app.set_output("hdmi"); self.app.start_show()
        for p in pids:
            self.app.report(rep(p), "1.2.3.4")

    def test_only_the_on_air_phone_is_told_to_stream(self):
        self.live("a", "b", "c")
        wants = {p: self.app.report(rep(p), "1.2.3.4")["stream"] for p in ("a", "b", "c")}
        self.assertEqual(wants, {"a": True, "b": False, "c": False})
        self.assertEqual(self.eng.last("pick"), "a")

    def test_tap_in_auto_cuts_and_stays_in_auto(self):
        self.live("a", "b")
        self.app.pick("b")
        self.assertEqual(self.app.state()["control"], "auto")
        self.assertEqual(self.eng.last("pick"), "b")
        self.assertTrue(self.app.report(rep("b"), "1.2.3.4")["stream"])

    def test_hold_is_temporary_and_release_goes_back(self):
        self.live("a", "b")
        self.app.hold("b")
        self.assertEqual(self.eng.last("pick"), "b")
        self.app.release()
        self.assertEqual(self.eng.last("pick"), "a")

    def test_feature_me_puts_the_phone_on_air_and_the_reply_says_so(self):
        self.live("a", "b")
        self.assertFalse(self.app.report(rep("b"), "1.2.3.4")["featured"])
        reply = self.app.report(rep("b", feature=True), "1.2.3.4")
        self.assertTrue(reply["featured"])
        self.assertEqual(self.eng.last("pick"), "b")
        self.assertTrue(self.app.report(rep("b", feature=True), "1.2.3.4")["featured"])   # still on, not toggled
        self.app.report(rep("b", feature=False), "1.2.3.4")
        self.assertEqual(self.eng.last("pick"), "a")

    def test_feature_me_does_nothing_while_no_show_is_on(self):
        self.live("a", "b")
        self.app.stop_show()
        reply = self.app.report(rep("b", feature=True), "1.2.3.4")
        self.assertFalse(reply["featured"])                                     # nobody goes on air outside a show
        self.assertFalse(reply["record"])                                       # (the phone reads this as "no show": the button greys out)

    def _secs(self, n):
        for _ in range(n):
            self.t[0] += 1; self.app.report(rep("a"), "1.2.3.4"); self.app.report(rep("b"), "1.2.3.4"); self.app.tick()

    def test_back_goes_to_the_camera_that_was_on_before_and_toggles_like_last_channel(self):
        self.live("a", "b", "c"); self.app.set_control("manual")
        with self.assertRaises(ValueError):
            self.app.back()                                                     # nothing before yet
        self.app.pick("a"); self.app.pick("b"); self.app.pick("c")
        self.app.back(); self.assertEqual("b", self.eng.last("pick"))
        self.app.back(); self.assertEqual("c", self.eng.last("pick"))           # again: back to where you were
        self.assertEqual("c", self.app.state()["on_air"])

    def test_back_skips_a_camera_that_has_gone(self):
        self.live("a", "b"); self.app.set_control("manual")
        self.app.pick("a"); self.app.pick("b")
        self.t[0] += 30; self.app.report(rep("b"), "1.2.3.4"); self.app.tick()   # a went silent
        with self.assertRaises(ValueError):
            self.app.back()
        self.assertEqual("b", self.eng.last("pick"))

    def _short_show(self, name="Horns"):
        self.live("a"); self.app.set_angle("a", {"name": name}); self.app.set_control("manual"); self.app.pick("a"); self._secs(3)
        self.app.stop_show()

    def test_every_finished_show_is_kept_and_only_the_last_ten(self):
        self.app.wall = lambda: 1_700_000_000.0 + self.t[0]
        self.assertEqual([], self.app.past_shows())
        for i in range(12):
            self._short_show(f"Cam{i}")
        shows = self.app.past_shows()
        self.assertEqual(10, len(shows))
        self.assertEqual("Cam11", shows[0]["report"]["airtime"][0]["name"])           # newest first
        self.assertEqual("Cam2", shows[-1]["report"]["airtime"][0]["name"])           # the two oldest fell off
        self.assertGreater(shows[0]["ended_at"], shows[1]["ended_at"])

    def test_past_shows_survive_a_restart_and_a_broken_file_is_ignored(self):
        self._short_show()
        app2 = App(self.path, self.eng, Registry(), self.audio, assets_dir=self.dir, now=lambda: 0)
        self.assertEqual(1, len(app2.past_shows()))
        open(os.path.join(os.path.dirname(self.path), "shows.json"), "w").write("{not json")
        self.assertEqual([], app2.past_shows())

    def test_stopping_with_nothing_on_air_for_a_moment_is_not_a_show_worth_keeping(self):
        self.live("a"); self.app.stop_show()                                          # started and stopped at once
        self.assertEqual([], self.app.past_shows())

    def test_there_is_no_set_length_or_countdown_the_director_stops_the_show_by_hand(self):
        st = self.app.state()
        self.assertNotIn("set_minutes", st); self.assertNotIn("left_s", st)
        self.live("a"); self._secs(4000)
        self.assertTrue(self.app.state()["show"])                             # nothing ends it for us
        self.assertFalse(hasattr(self.app, "set_set_minutes"))

    def test_airtime_counts_the_seconds_each_camera_was_on_the_tvs(self):
        self.live("a", "b"); self.app.set_control("manual")
        self.app.pick("a"); self._secs(5)
        self.app.pick("b"); self._secs(3)
        air = self.app.state()["airtime"]
        self.assertAlmostEqual(5, air["a"], delta=1.1); self.assertAlmostEqual(3, air["b"], delta=1.1)

    def test_airtime_restarts_with_the_show_and_survives_stop_show_for_the_report(self):
        self.live("a", "b"); self.app.set_control("manual"); self.app.pick("a"); self._secs(4)
        self.app.stop_show(); self._secs(3)
        self.assertGreater(self.app.state()["airtime"]["a"], 2)             # kept after Stop, for the show report
        self.assertAlmostEqual(self.app.state()["airtime"]["a"], 4, delta=1.1)    # and not counting while stopped
        self.app.start_show(); self.assertEqual({}, self.app.state()["airtime"])

    def test_the_show_report_has_length_cuts_airtime_by_name_and_lowest_battery(self):
        self.live("a", "b"); self.app.set_control("manual")
        self.app.set_angle("a", {"name": "Horns"}); self.app.set_angle("b", {"name": "Wide"})
        self.app.pick("a"); self._secs(4)
        self.app.report(rep("b", battery_pct=31), "1.2.3.4"); self.app.pick("b"); self._secs(2)
        self.app.report(rep("b", battery_pct=55), "1.2.3.4")
        self.app.stop_show()
        r = self.app.state()["report"]
        self.assertFalse(r["running"]); self.assertGreaterEqual(r["seconds"], 5); self.assertLessEqual(r["seconds"], 8)
        self.assertGreaterEqual(r["cuts"], 2)
        self.assertEqual("Horns", r["airtime"][0]["name"])                              # most airtime first
        self.assertEqual({"Horns", "Wide"}, {x["name"] for x in r["airtime"]})
        self.assertEqual(31, [x for x in r["lowest_battery"] if x["name"] == "Wide"][0]["pct"])

    def test_a_long_gap_between_ticks_is_not_counted_as_airtime(self):
        self.live("a"); self.app.set_control("manual"); self.app.pick("a"); self._secs(2)
        self.t[0] += 600; self.app.tick()                                   # the Pi was suspended / the Mac slept
        self.assertLess(self.app.state()["airtime"]["a"], 5)

    def _clip_maker(self):
        made = []
        def make(path):
            open(path, "wb").write(b"ts"); made.append(path)
        self.app.make_test_clip = make
        return made

    def test_test_tvs_puts_a_test_pattern_on_the_screens_only_between_shows(self):
        made = self._clip_maker()
        self.app.set_test_tvs(True)
        self.assertTrue(self.app.state()["test_tvs"]); self.assertEqual(1, len(made))
        self.assertEqual(made[0], self.eng.defined["testpattern"][2]); self.assertEqual("testpattern", self.eng.last("override"))
        self.app.set_test_tvs(False)
        self.assertFalse(self.app.state()["test_tvs"]); self.assertIsNone(self.eng.last("override"))
        self.app.set_test_tvs(True); self.assertEqual(1, len(made))                      # the clip is made once
        self.app.set_test_tvs(False); self.app.start_show()
        with self.assertRaises(ValueError):
            self.app.set_test_tvs(True)                                                  # not while the show is on air

    def test_the_test_pattern_ends_by_itself_and_when_the_show_starts(self):
        self._clip_maker(); self.app.set_test_tvs(True)
        self.t[0] += 61; self.app.tick()
        self.assertFalse(self.app.state()["test_tvs"]); self.assertIsNone(self.eng.last("override"))
        self.app.set_test_tvs(True); self.app.start_show()
        self.assertFalse(self.app.state()["test_tvs"])

    def test_a_missing_ffmpeg_is_a_clear_error_not_a_crash(self):
        def boom(path): raise OSError("no ffmpeg")
        self.app.make_test_clip = boom
        with self.assertRaises(ValueError):
            self.app.set_test_tvs(True)
        self.assertFalse(self.app.state()["test_tvs"])

    def test_rig_health_warns_when_the_machine_is_hot_or_swamped(self):
        self.app.read_rig = lambda: {"load": 0.3, "cpus": 4, "temp_c": 52.0}
        self.assertEqual([], self.app.state()["rig"]["warn"])
        self.app.read_rig = lambda: {"load": 0.3, "cpus": 4, "temp_c": 78.0}
        self.assertIn("hot", self.app.state()["rig"]["warn"][0])
        self.app.read_rig = lambda: {"load": 7.5, "cpus": 4, "temp_c": None}
        self.assertEqual([], self.app.state()["rig"]["warn"])                        # load alone says nothing any more (2026-11-30)
        self.assertEqual(7.5, self.app.state()["rig"]["load"])                       # but the number stays for the history
        self.assertIsNone(self.app.state()["rig"]["temp_c"])                         # a Mac has no sensor: no temperature, no warning

    def _health(self, **v):
        self.app.read_rig = lambda: {"load": 9.0, "cpus": 4, "temp_c": 50.0}
        self.app.health = types.SimpleNamespace(latest=v)

    def _warn(self):
        return self.app.state()["rig"]["warn"]

    def test_a_late_picture_is_a_chip_only_after_five_seconds(self):
        self._health(lag_mux_s=2.1)
        self.assertEqual([], self._warn())                                           # a blip is not a warning
        self.t[0] += 4.0; self.assertEqual([], self._warn())
        self.t[0] += 1.5
        self.assertEqual(["the picture is running late (mux 2.1 s)"], self._warn())
        self._health(lag_mux_s=0.2)
        self.assertEqual([], self._warn())                                           # and it goes when it catches up

    def test_the_late_chip_names_the_worst_stage(self):
        self._health(lag_mux_s=1.6, lag_hls_s=3.4, q_engine_s=0.1)
        self._warn(); self.t[0] += 6.0
        self.assertEqual(["the picture is running late (HLS 3.4 s)"], self._warn())

    def test_a_late_stage_that_flickers_does_not_stay_flagged(self):
        self._health(lag_mux_s=2.0); self._warn(); self.t[0] += 3.0
        self._health(lag_mux_s=0.1); self._warn(); self.t[0] += 3.0      # caught up: the clock restarts
        self._health(lag_mux_s=2.0); self._warn(); self.t[0] += 3.0
        self.assertEqual([], self._warn())

    def test_a_maxed_cpu_names_the_busiest_job_after_ten_seconds(self):
        self._health(cpu_total=388.0, cpu_mux=40.0, cpu_hdmi=210.0, cpu_lights=30.0)
        self._warn(); self.t[0] += 9.0
        self.assertEqual([], self._warn())
        self.t[0] += 2.0
        self.assertEqual(["the Pi's CPU is maxed (97%, mostly hdmi)"], self._warn())
        self._health(cpu_total=150.0); self.assertEqual([], self._warn())

    def test_iowait_is_not_a_busy_chip(self):
        self._health(cpu_total=60.0, load1=9.0)                                      # the load is high, the cores are idle
        self._warn(); self.t[0] += 60.0
        self.assertEqual([], self._warn())

    def test_the_sound_feed_chip_needs_new_stalls_while_the_feed_is_on(self):
        st = {"source": "desk", "dry": 10, "a_gaps": 0}
        self.app.engine.show_audio = types.SimpleNamespace(status=lambda: dict(st))
        self._health()
        self.assertEqual([], self._warn())                                           # first look: just the baseline
        self.t[0] += 5.0; st["dry"] = 11; self.assertEqual([], self._warn())         # one is not a pattern
        self.t[0] += 5.0; st["dry"] = 14
        self.assertEqual(["the show sound's feed is stalling"], self._warn())
        self.t[0] += 40.0                                                            # no new stalls for a while: it clears
        self.assertEqual([], self._warn())

    def test_the_aux_dongles_normal_lumps_are_not_a_stalling_feed(self):
        st = {"source": "aux", "dry": 144, "a_gaps": 700}
        self.app.engine.show_audio = types.SimpleNamespace(status=lambda: dict(st))
        self._health(); self._warn()
        for _ in range(4):
            self.t[0] += 10.0; st["a_gaps"] += 20                                    # two gaps a second, as the dongle does
            self.assertEqual([], self._warn())

    def test_no_sound_feed_chip_when_there_is_no_feed(self):
        st = {"source": "", "dry": 0, "a_gaps": 0}
        self.app.engine.show_audio = types.SimpleNamespace(status=lambda: dict(st))
        self._health(); self._warn()
        self.t[0] += 5.0; st["dry"] = 20
        self.assertEqual([], self._warn())                                           # a dead feed is the mixer check's job, not this chip's

    def test_throttling_now_is_a_chip_but_old_throttling_is_not(self):
        self._health(throttled=float(0x50005))
        self.assertEqual(["the Pi is slowing itself down (power or heat)"], self._warn())
        self._health(throttled=float(0x50000))                                       # since boot only: over
        self.assertEqual([], self._warn())

    def test_rig_health_survives_a_broken_reader(self):
        def boom(): raise OSError("no /proc")
        self.app.read_rig = boom
        self.assertEqual([], self.app.state()["rig"]["warn"])

    def ready(self):
        return self.app.state()["ready"]

    def test_ready_check_is_green_when_every_phone_is_fit_to_start(self):
        self.app.report(rep("a", free_gb=100.0, storage_minutes_left=500, wifi_rssi=-50, charging=False), "1.2.3.4")
        r = self.ready()
        self.assertEqual([p for p in r["problems"] if "band" not in p], [])

    def test_ready_check_names_each_problem_with_the_phone(self):
        self.app.report(rep("a", battery_pct=12, charging=False), "1.2.3.4"); self.app.set_angle("a", {"name": "Horns"})
        self.app.report(rep("b", storage_minutes_left=20), "1.2.3.4"); self.app.set_angle("b", {"name": "Wide"})
        self.app.report(rep("c", thermal=2, wifi_rssi=-82, tilt_deg=60), "1.2.3.4"); self.app.set_angle("c", {"name": "Back"})
        text = " | ".join(self.ready()["problems"])
        for want in ("Horns: battery 12%", "Wide: storage for only 20 min", "Back: hot", "Back: weak Wi-Fi", "Back: tipped over"):
            self.assertIn(want, text)
        self.assertFalse(self.ready()["ok"])

    def test_ready_check_uses_fixed_floors_not_a_set_length(self):
        self.app.report(rep("a", battery_pct=60, minutes_left=50, charging=False, storage_minutes_left=500), "1.2.3.4")
        self.app.set_angle("a", {"name": "Horns"})
        self.assertEqual([], [p for p in self.ready()["problems"] if "Horns" in p])       # 50 min of battery is not a complaint any more
        self.app.report(rep("a", storage_minutes_left=45, charging=True), "1.2.3.4")
        self.assertIn("Horns: storage for only 45 min", self.ready()["problems"])
        self.app.report(rep("a", storage_minutes_left=90, charging=True), "1.2.3.4")
        self.assertNotIn("Horns: storage for only 90 min", " | ".join(self.ready()["problems"]))

    def test_a_low_battery_on_the_charger_is_fine_and_a_silent_phone_is_not_connected(self):
        self.app.report(rep("a", battery_pct=12, charging=True), "1.2.3.4"); self.app.set_angle("a", {"name": "Horns"})
        self.assertNotIn("Horns: battery", " | ".join(self.ready()["problems"]))
        self.t[0] += 30
        self.assertIn("Horns: not connected", self.ready()["problems"])

    def test_ready_check_names_phones_running_an_older_app(self):
        self.app.report(rep("a", app="0.19"), "1.2.3.4"); self.app.set_angle("a", {"name": "Horns"})
        self.app.report(rep("b", app="0.21"), "1.2.3.4"); self.app.set_angle("b", {"name": "Wide"})
        self.app.report(rep("c", app="sim"), "1.2.3.4"); self.app.set_angle("c", {"name": "Fake"})          # not a version: ignored
        self.app.report(rep("d", app="0.18a"), "1.2.3.4"); self.app.set_angle("d", {"name": "Old"})          # letter suffixes still compare
        self.app.report(rep("e", app="0.21"), "1.2.3.4"); self.app.set_angle("e", {"name": "New"})           # newer is fine
        p = self.ready()["problems"]
        self.assertIn("Horns: app 0.19 is older than 0.21 (update it)", p)
        self.assertIn("Old: app 0.18a is older than 0.21 (update it)", p)
        text = " | ".join(p)
        for fine in ("Wide: app", "Fake: app", "New: app"):
            self.assertNotIn(fine, text)

    def test_ready_check_says_when_the_guest_relay_is_down_but_only_if_guests_are_on(self):
        self.app.probe_relay = lambda: False
        self.assertNotIn("relay", " | ".join(self.ready()["problems"]))                  # no film link on this run: nothing to warn about
        self.app.tls_port = 9443
        self.assertIn("guests cannot film: the camera relay (MediaMTX) is not running", self.ready()["problems"])
        self.app.probe_relay = lambda: True; self.t[0] += 6                              # past the few-seconds cache
        self.assertNotIn("relay", " | ".join(self.ready()["problems"]))

    def test_the_relay_probe_is_not_repeated_every_poll(self):
        calls = []
        self.app.tls_port = 9443
        self.app.probe_relay = lambda: calls.append(1) or True
        for _ in range(5):
            self.ready()
        self.assertEqual(1, len(calls))                                                   # cached for a few seconds
        self.t[0] += 10; self.ready()
        self.assertEqual(2, len(calls))

    def test_problems_that_have_a_fix_say_which_one(self):
        self.app.report(rep("a", app="0.19"), "1.2.3.4"); self.app.set_angle("a", {"name": "Horns"})
        r = self.ready()
        self.assertEqual(len(r["problems"]), len(r["fix"]))                               # one fix entry per problem, same order
        fixes = dict(zip(r["problems"], r["fix"]))
        self.assertEqual("band", fixes["no band chosen"])
        self.assertEqual("install", fixes["Horns: app 0.19 is older than 0.21 (update it)"])
        self.assertEqual("", dict(zip(self.ready()["problems"], self.ready()["fix"])).get("Horns: not connected", ""))

    def _sinks(self, **sinks):
        self.eng.status = lambda: {"current": None, "live": [], "output": "hdmi", "sinks": sinks}

    def test_ready_check_says_when_the_show_sound_had_to_be_dropped_to_keep_the_picture(self):
        self.eng.status = lambda: {"current": None, "live": [], "output": "hdmi", "sinks": {}, "show_sound": {"mux": True, "bypassed": False}}
        self.assertNotIn("sound", " | ".join(self.ready()["problems"]))
        self.eng.status = lambda: {"current": None, "live": [], "output": "hdmi", "sinks": {}, "show_sound": {"mux": True, "bypassed": True}}
        self.assertIn("the show's sound is not in the program (the picture is fine): restart the video app to try again", self.ready()["problems"])

    def test_ready_check_says_when_the_tv_player_is_not_running_but_only_if_there_is_one(self):
        self._sinks(hdmi={"on": False, "configured": False})                                 # a Mac or a sim: no HDMI player at all
        self.assertNotIn("HDMI", " | ".join(self.ready()["problems"]))
        self._sinks(hdmi={"on": False, "configured": True})
        self.assertIn("the TVs' HDMI player is not running (cable out, or no TV switched on?)", self.ready()["problems"])
        self._sinks(hdmi={"on": True, "configured": True})
        self.assertNotIn("HDMI", " | ".join(self.ready()["problems"]))

    def test_ready_check_warns_when_the_web_view_has_no_room(self):
        self.app.disk_free_mb = lambda: 40.0
        self.assertIn("almost no space left for the web view (40 MB)", self.ready()["problems"])
        self.app.disk_free_mb = lambda: 900.0
        self.assertNotIn("space", " | ".join(self.ready()["problems"]))
        self.app.disk_free_mb = lambda: None                                                 # nowhere to check: say nothing
        self.assertNotIn("space", " | ".join(self.ready()["problems"]))

    def test_ready_check_wants_a_phone_and_a_band(self):
        self.assertIn("no phones connected yet", self.ready()["problems"]); self.assertIn("no band chosen", self.ready()["problems"])

    def test_guests_and_phones_kept_out_do_not_count_against_ready(self):
        self.app.report(rep("a", battery_pct=5), "1.2.3.4"); self.app.set_angle("a", {"enabled": False})
        self.assertNotIn("battery", " | ".join(self.ready()["problems"]))

    def test_the_reply_says_on_air_whoever_put_the_phone_there(self):
        self.live("a", "b")
        self.app.pick("b")                                       # an iPad tap, not the phone's Feature me
        self.assertTrue(self.app.report(rep("b"), "1.2.3.4")["on_air"])
        self.assertFalse(self.app.report(rep("a"), "1.2.3.4")["on_air"])

    def test_a_cut_wakes_the_long_poll_of_the_phone_going_on_air(self):
        self.live("a", "b")
        self.app.report(rep("b"), "1.2.3.4")
        out = {}
        th = threading.Thread(target=lambda: out.update(self.app.poll(rep("b", streaming=False), "1.2.3.4", wait=3.0)))
        t0 = time.monotonic(); th.start(); time.sleep(0.2)
        self.app.pick("b")
        th.join(4)
        self.assertTrue(out.get("on_air"))
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_an_ipad_tap_on_another_camera_turns_the_phone_button_off(self):
        self.live("a", "b", "c")
        self.app.report(rep("b", feature=True), "1.2.3.4")
        self.app.pick("c")
        reply = self.app.report(rep("b", feature=True), "1.2.3.4")   # the phone has not heard yet: no new press
        self.assertFalse(reply["featured"])
        self.assertEqual(self.eng.last("pick"), "c")

    def test_a_poll_wakes_when_the_phone_is_no_longer_featured(self):
        self.live("a", "b", "c")
        self.app.report(rep("b", feature=True), "1.2.3.4")
        out = {}
        th = threading.Thread(target=lambda: out.update(self.app.poll(rep("b", feature=True), "1.2.3.4", wait=3.0)))
        t0 = time.monotonic(); th.start(); time.sleep(0.1)
        self.app.pick("c"); th.join(4)
        self.assertFalse(out["featured"])
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_release_of_one_finger_keeps_the_other(self):
        self.live("a", "b", "c")
        self.app.hold("b"); self.app.hold("c")
        self.assertEqual(self.eng.last("pick"), "c")
        self.app.release(angle="c")
        self.assertEqual(self.eng.last("pick"), "b")
        self.app.release(angle="b")
        self.assertEqual(self.eng.last("pick"), "a")

    def test_state_lists_featured_angles(self):
        self.live("a", "b")
        self.app.report(rep("b", feature=True), "1.2.3.4")
        st = self.app.state()
        self.assertEqual(["b"], st["director"]["featured"])
        self.assertTrue([x for x in st["angles"] if x["id"] == "b"][0]["featured"])

    def crops(self, pid):
        return [c for c in self.app.report(rep(pid), "1.2.3.4")["commands"] if c["cmd"] == "crop"]

    def test_zoom_tells_the_on_air_phone_to_crop_its_stream(self):
        self.live("a", "b")
        self.app.zoom(0.25, 0.75)
        self.assertEqual([{"cmd": "crop", "x": 0.25, "y": 0.75, "scale": 2.0, "ramp_s": 1.2}], self.crops("a"))
        self.assertEqual([], self.crops("b"))
        self.app.zoom_off()
        self.assertEqual([{"cmd": "crop", "x": 0.25, "y": 0.75, "scale": 1.0, "ramp_s": 1.5}], self.crops("a"))

    def test_moving_the_finger_while_zoomed_pans_the_crop(self):
        self.live("a", "b")
        self.app.zoom(0.25, 0.75); self.crops("a")
        self.app.zoom_move(0.6, 0.4)
        self.assertEqual([{"cmd": "crop", "x": 0.6, "y": 0.4, "scale": 2.0, "ramp_s": 0.5}], self.crops("a"))
        self.app.zoom_move(5, -5)                                   # kept inside the picture
        c = self.crops("a")[0]; self.assertEqual((1.0, 0.0), (c["x"], c["y"]))

    def test_a_pan_when_not_zoomed_or_after_let_go_is_ignored(self):
        self.live("a")
        self.app.zoom_move(0.5, 0.5); self.assertEqual([], self.crops("a"))
        self.app.zoom(0.5, 0.5); self.crops("a")
        self.app.zoom_off(); self.crops("a")
        self.app.zoom_move(0.9, 0.9); self.assertEqual([], self.crops("a"))      # a late move must not re-zoom

    def test_a_zoom_stays_with_no_finger_down_and_a_pan_resets_the_idle_clock(self):
        self.live("a", "b"); self.app.report(rep("a"), "1.2.3.4")
        self.app.zoom(0.5, 0.5); self.crops("a")
        self.t[0] += 40; self.app.zoom_move(0.6, 0.5); self.crops("a")
        self.t[0] += 40; self.app.tick()
        self.assertEqual([], self.crops("a"))                       # 40 s since the pan: still zoomed
        self.t[0] += 10; self.app.tick()
        c = self.crops("a")
        self.assertEqual([{"cmd": "crop", "x": 0.6, "y": 0.5, "scale": 1.0, "ramp_s": 1.5}], c)   # 50 s idle: eases out by itself

    def test_zoom_with_nothing_on_air_is_refused(self):
        with self.assertRaises(ValueError):
            self.app.zoom(0.5, 0.5)

    def test_zoom_point_is_kept_inside_the_picture(self):
        self.live("a"); self.app.report(rep("a"), "1.2.3.4")      # the cut has landed
        self.app.zoom(-3, 9)
        c = self.crops("a")[0]
        self.assertEqual((0.0, 1.0), (c["x"], c["y"]))

    def test_a_tap_during_a_zoom_drops_the_crop_at_once(self):
        self.live("a", "b")
        self.app.zoom(0.5, 0.5); self.crops("a")
        self.app.pick("b")
        self.assertEqual([{"cmd": "crop", "x": 0.5, "y": 0.5, "scale": 1.0, "ramp_s": 0.0}], self.crops("a"))
        self.assertEqual(self.eng.last("pick"), "b")

    def test_auto_cycles_on_the_interval_from_settings(self):
        self.app.set_interval(4)
        self.live("a", "b")
        self.eng.current = "a"
        for _ in range(5):
            self.t[0] += 1; self.app.tick()
        self.assertEqual(self.eng.last("pick"), "b")
        app2 = App(self.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir, now=lambda: 0)
        self.assertEqual(app2.state()["interval"], 4)

    def test_a_phone_that_went_quiet_is_not_put_on_air(self):
        self.live("a", "b")
        self.t[0] += 20
        self.app.report(rep("b"), "1.2.3.4")        # a has not reported for 20 s
        self.app.tick()
        self.assertEqual(self.eng.last("pick"), "b")

    def test_engine_always_runs_manual_and_the_director_owns_the_mode(self):
        for m in ("auto", "manual", "smart"):
            self.app.set_control(m)
            self.assertEqual(self.eng.last("control"), "manual")
            self.assertEqual(self.app.state()["control"], m)
        for bad in ("hold", "nonsense"):
            with self.assertRaises(ValueError):
                self.app.set_control(bad)

    def test_old_hold_setting_loads_as_manual(self):
        json.dump({"control": "hold"}, open(self.path, "w"))
        app = App(self.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir, now=lambda: 0)
        self.assertEqual(app.state()["control"], "manual")

    def test_poll_returns_at_once_when_a_command_is_waiting(self):
        self.app.report(rep("a"), "1.2.3.4")
        self.app.command("a", {"cmd": "snapshot"})
        t0 = time.monotonic()
        reply = self.app.poll(rep("a"), "1.2.3.4", wait=2.0)
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual([c["cmd"] for c in reply["commands"]], ["snapshot"])

    def test_poll_waits_when_nothing_changed(self):
        self.app.report(rep("a", streaming=False), "1.2.3.4")
        t0 = time.monotonic()
        self.app.poll(rep("a", streaming=False), "1.2.3.4", wait=0.3)
        self.assertGreaterEqual(time.monotonic() - t0, 0.29)

    def test_poll_answers_at_once_when_the_phone_disagrees_with_what_is_wanted(self):
        self.live("a")                                       # a is wanted on air ...
        self.app.report(rep("a"), "1.2.3.4")
        t0 = time.monotonic()
        reply = self.app.poll(rep("a", streaming=False), "1.2.3.4", wait=2.0)   # ... but says it is not streaming (app restarted)
        self.assertTrue(reply["stream"])
        self.assertLess(time.monotonic() - t0, 0.5)

    def test_a_phone_slow_to_start_does_not_make_the_poll_spin(self):
        self.live("a")
        self.app.poll(rep("a", streaming=False), "1.2.3.4", wait=0.01)
        t0 = time.monotonic()
        self.app.poll(rep("a", streaming=False), "1.2.3.4", wait=0.3)        # asked once already: wait for real now
        self.assertGreaterEqual(time.monotonic() - t0, 0.29)

    def test_poll_wakes_the_moment_the_phone_is_wanted_on_air(self):
        self.live("a", "b")
        self.app.poll(rep("b"), "1.2.3.4", wait=0.01)                 # b learns it is not wanted
        out = {}
        def waiter():
            t0 = time.monotonic(); out["r"] = self.app.poll(rep("b"), "1.2.3.4", wait=3.0); out["dt"] = time.monotonic() - t0
        th = threading.Thread(target=waiter); th.start()
        time.sleep(0.15)
        self.app.pick("b")
        th.join(4)
        self.assertTrue(out["r"]["stream"])
        self.assertLess(out["dt"], 0.6)

    def test_cutting_to_a_prewarmed_phone_asks_it_for_a_keyframe_now(self):
        self.live("a", "b")
        self.app.poll(rep("b", streaming=False), "1.2.3.4", wait=0)
        for _ in range(5):                                  # into the prewarm window: b streams but is not on air
            self.t[0] += 1; self.app.tick()
        self.assertTrue(self.app.report(rep("b"), "1.2.3.4")["stream"])
        self.t[0] += 1.1; self.app.tick()                   # the cut
        self.assertEqual(self.eng.last("pick"), "b")
        self.assertIn("keyframe", [c["cmd"] for c in self.app.report(rep("b"), "1.2.3.4")["commands"]])

    def test_stream_down_alert_waits_for_the_phone_to_get_going(self):
        self.live("a")
        self.app.report(rep("a", streaming=False, stream_ok=False), "1.2.3.4")
        kinds = lambda: {x["kind"] for x in self.app.state()["angles"][0]["phone"]["alerts"]}
        self.assertNotIn("stream", kinds())                  # just asked: give it a moment
        self.t[0] += 9
        self.app.report(rep("a", streaming=False, stream_ok=False), "1.2.3.4")
        self.assertIn("stream", kinds())

    def test_show_log_records_show_and_cuts(self):
        self.live("a", "b")
        self.app.pick("b")
        lines = [json.loads(l) for l in open(self.app.log_path)]
        evs = [(l["ev"], l.get("angle"), l.get("on")) for l in lines]
        self.assertIn(("show", None, True), evs)
        self.assertIn(("cut", "b", None), evs)

    def test_show_log_says_how_long_each_cut_took_to_land(self):
        """So a slow comeback ("a phone that hadnt been selected in a while seems to take a while") is measured in real use."""
        self.live("a", "b")
        self.eng.pick = lambda n: self.eng.calls.append(("pick", n))       # the cut does not land by itself now
        self.app.pick("b")
        self.t[0] += 2.5; self.eng.current = "b"
        self.app.report(rep("a"), "1.2.3.4"); self.app.report(rep("b"), "1.2.3.4"); self.app.tick()
        landed = [x for x in (json.loads(l) for l in open(self.app.log_path)) if x["ev"] == "landed" and x["angle"] == "b"]
        self.assertEqual(1, len(landed))
        self.assertAlmostEqual(2.5, landed[0]["s"], places=2)
        self.assertFalse(landed[0]["warm"])                                  # b was not already sending when asked

    def test_show_log_says_what_is_really_on_air_when_it_changes_and_what_was_wanted(self):
        """2026-12-12: the log said 8 cuts but the viewer sat on one camera; only 3 cuts "landed". Now the log also keeps what the engine
        really put out, so a cut that never arrives shows up as a gap between wanted and on air."""
        self.live("a", "b")
        self.eng.pick = lambda n: self.eng.calls.append(("pick", n))       # the cut does not land by itself
        self.eng.current = "a"
        self.app.pick("b"); self.app.tick()
        self.t[0] += 3; self.eng.current = "b"; self.app.tick(); self.app.tick()                 # no change: no second line
        progs = [(x["angle"], x.get("wanted")) for x in (json.loads(l) for l in open(self.app.log_path)) if x["ev"] == "on_air"]
        self.assertEqual(["a", "b"], [p[0] for p in progs])               # one line per change, never a repeat
        self.assertEqual("b", progs[-1][1])                               # and what the Director wanted when it arrived

    def test_output_modes_are_validated(self):
        with self.assertRaises(ValueError):
            self.app.set_output("projector")

    def _logo(self, band="The Band"):
        d = os.path.join(self.dir, "assets", band, "logos"); os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "logo.ts"); open(p, "wb").write(b"x"); return p

    def test_silence_shows_the_band_logo_and_sound_brings_the_angles_back(self):
        self._logo(); self.app.reload_assets(); self.app.set_band("The Band")
        self.assertEqual(self.eng.defined["logo"][0], "clip")
        self.audio.v = ([0.0] * 4, True)
        for _ in range(7):
            self.t[0] += 1; self.app.tick()
        self.assertEqual(self.eng.last("override"), "logo")
        self.audio.v = ([0.5] * 4, False)
        for _ in range(3):
            self.t[0] += 1; self.app.tick()
        self.assertFalse(self.app.state()["audio"]["silent"])   # no phone yet: the logo stays (nothing else to show)

    def _quiet_with_a_phone(self):
        self._logo(); self.app.reload_assets(); self.app.set_band("The Band")
        self.app.set_output("hdmi"); self.app.start_show()
        for pid in ("a", "b"):
            self.app.report(rep(pid), "1.2.3.4")
        self.app.tick()
        self.audio.v = ([0.0] * 4, True)
        for _ in range(7):
            self.t[0] += 1; self.app.report(rep("a"), "1.2.3.4"); self.app.report(rep("b"), "1.2.3.4"); self.app.tick()
        self.assertEqual(self.eng.last("override"), "logo")

    def _video(self, band="The Band", name="backdrop.ts"):
        d = os.path.join(self.dir, "assets", band, "loops"); os.makedirs(d, exist_ok=True)
        p = os.path.join(d, name); open(p, "wb").write(b"v"); return p

    def test_logos_and_videos_are_listed_and_the_backdrop_set_starts_as_every_logo(self):
        logo = self._logo(); self._video(); self.app.reload_assets(); self.app.set_band("The Band")
        st = self.app.state()
        self.assertEqual([("logos/logo.ts", "logo", True), ("loops/backdrop.ts", "video", False)],
                         [(x["id"], x["kind"], x["in_set"]) for x in st["sources"]])
        self.assertEqual(["logos/logo.ts"], st["backdrop"]["set"])
        self.assertEqual(logo, self.eng.defined["logo"][2])

    def test_the_backdrop_set_is_chosen_per_band_needs_one_and_is_remembered(self):
        self._logo(); vid = self._video(); self.app.reload_assets(); self.app.set_band("The Band")
        self.app.set_backdrop_set(["loops/backdrop.ts"])
        self.assertEqual(["loops/backdrop.ts"], self.app.state()["backdrop"]["set"])
        with self.assertRaises(ValueError):
            self.app.set_backdrop_set([])
        with self.assertRaises(ValueError):
            self.app.set_backdrop_set(["loops/nope.ts"])
        app2 = App(self.path, self.eng, Registry(), self.audio, assets_dir=os.path.join(self.dir, "assets"), now=lambda: self.t[0])
        self.assertEqual(["loops/backdrop.ts"], app2.state()["backdrop"]["set"])
        self.assertEqual(vid, self.eng.defined["logo"][2])

    def _quiet_ticks(self, seconds):
        for _ in range(int(seconds)):
            self.t[0] += 1; self.app.report(rep("a"), "1.2.3.4"); self.app.report(rep("b"), "1.2.3.4"); self.app.tick()

    def test_each_time_the_backdrop_comes_on_it_picks_one_from_the_set_and_stays_on_it(self):
        logo = self._logo(); vid = self._video(); self._video(name="b2.ts"); self.app.reload_assets(); self.app.set_band("The Band")
        self.app.set_backdrop_set(["logos/logo.ts", "loops/backdrop.ts", "loops/b2.ts"])
        self._quiet_with_a_phone()
        picks = []
        for _ in range(8):
            first = self.eng.defined["logo"][2]
            self._quiet_ticks(20)
            self.assertEqual(first, self.eng.defined["logo"][2])           # stays on the one it picked through the quiet
            picks.append(first)
            self.audio.v = ([0.3] * 4, False); self.audio.silent_for = 0.0; self._quiet_ticks(3)     # music
            self.audio.v = ([0.0] * 4, True); self.audio.silent_for = None; self._quiet_ticks(8)      # quiet again
        self.assertTrue(all(picks[i] != picks[i + 1] for i in range(len(picks) - 1)))  # never the same one twice running
        self.assertGreaterEqual(len(set(picks)), 2)

    def test_tapping_the_backdrop_tile_puts_it_on_now(self):
        self._logo(); self.app.reload_assets(); self.app.set_band("The Band")
        self.app.start_show()
        self.app.pick("logo")
        self.assertEqual("logo", self.eng.last("override"))

    def test_auto_backdrop_is_its_own_switch_and_remembered(self):
        self._quiet_with_a_phone()
        self.assertTrue(self.app.state()["auto_backdrop"])
        self.app.set_auto_backdrop(False); self._quiet_ticks(2)
        self.assertIsNone(self.eng.last("override"))
        app2 = App(self.path, self.eng, Registry(), self.audio, assets_dir=os.path.join(self.dir, "assets"), now=lambda: self.t[0])
        self.assertFalse(app2.state()["auto_backdrop"])

    def _corner(self, band="The Band"):
        d = os.path.join(self.dir, "assets", band); os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "corner-logo.png"); open(p, "wb").write(b"png"); return p

    def test_corner_logo_is_on_by_default_and_not_offered_without_a_file(self):
        self._logo(); self.app.reload_assets(); self.app.set_band("The Band")
        self.assertEqual({"available": False, "on": False}, self.app.state()["corner_logo"])
        with self.assertRaises(ValueError):
            self.app.set_logo_on(True)
        p = self._corner(); self.app.reload_assets()
        self.assertEqual({"available": True, "on": True}, self.app.state()["corner_logo"])        # 2026-12-21: on until the owner turns it off (the switch is in the Effects window)
        self.assertEqual(p, self.eng.last("corner_logo"))

    def test_the_logo_switch_gives_the_engine_the_bands_file_and_off_takes_it_away(self):
        self._logo(); p = self._corner(); self.app.reload_assets(); self.app.set_band("The Band")
        self.app.set_logo_on(False)
        self.assertIsNone(self.eng.last("corner_logo"))
        self.assertFalse(self.app.state()["corner_logo"]["on"])
        self.app.set_logo_on(True)
        self.assertEqual(p, self.eng.last("corner_logo"))
        self.assertTrue(self.app.state()["corner_logo"]["on"])

    def test_the_logo_switch_is_per_band_and_remembered(self):
        self._logo("A"); self._logo("B"); pa = self._corner("A"); self._corner("B"); self.app.reload_assets(); self.app.set_band("A")
        self.app.set_logo_on(False)
        self.app.set_band("B")
        self.assertTrue(self.app.state()["corner_logo"]["on"])                       # B was never switched off: on by default
        self.app.set_band("A")
        self.assertFalse(self.app.state()["corner_logo"]["on"]); self.assertIsNone(self.eng.last("corner_logo"))      # A was switched off
        self.app.set_logo_on(True); self.app.set_logo_on(False)
        self.assertIsNone(self.eng.last("corner_logo"))
        app2 = App(self.path, self.eng, Registry(), self.audio, assets_dir=os.path.join(self.dir, "assets"), now=lambda: self.t[0])
        self.assertFalse(app2.state()["corner_logo"]["on"] and app2.s["band"] == "A")      # saved with the other settings
        self.assertEqual({"A": False}, dict(app2.s["logo_on"]))

    def test_the_corner_logo_is_blocked_where_the_machine_cannot_afford_it(self):
        """The Pi: the logo overlay re-encodes the program (one core at 100%, dropped frames, lag), so there it is not offered and a saved
        'on' does nothing. The Mac keeps it."""
        self._logo(); self._corner(); self.app.reload_assets(); self.app.set_band("The Band")
        self.app.set_logo_on(True)
        self.assertTrue(self.app.state()["corner_logo"]["on"])                       # saved on, the Mac would show it
        self.app.corner_logo_ok = False                                              # what __main__ sets on the Pi
        self.app._sync_corner_logo()
        self.assertEqual({"available": False, "on": False}, self.app.state()["corner_logo"])
        self.assertIsNone(self.eng.last("corner_logo"))                              # the engine is told: no logo
        with self.assertRaises(ValueError):
            self.app.set_logo_on(True)

    def test_the_stream_size_sets_the_logo_width(self):
        self._logo(); self._corner(); self.app.reload_assets(); self.app.set_band("The Band")
        self.app.set_logo_on(True)
        self.assertEqual(330, [c for c in self.eng.calls if c[0] == "corner_logo"][-1][2])

    def test_unknown_source_is_refused(self):
        self._logo(); self.app.reload_assets(); self.app.set_band("The Band")
        with self.assertRaises(ValueError):
            self.app.set_backdrop_set(["loops/nope.ts"])

    def test_the_logo_follows_the_lights_silent_for_like_auto_dim(self):
        self._logo(); self.app.reload_assets(); self.app.set_band("The Band")
        self.app.set_output("hdmi"); self.app.start_show()
        self.app.report(rep("a"), "1.2.3.4"); self.app.tick()
        self.audio.silent_for = 0.0; self.app.tick()
        self.assertNotEqual(self.eng.last("override"), "logo")
        self.audio.v = ([0.0] * 4, False)              # the slow no_signal still says "sound": silent_for wins
        self.t[0] += 1.8; self.audio.silent_for = 1.8; self.app.report(rep("a"), "1.2.3.4"); self.app.tick()
        self.assertEqual(self.eng.last("override"), "logo")
        self.t[0] += 0.05; self.audio.silent_for = 0.0; self.app.tick()
        self.t[0] += 0.1; self.app.tick()
        self.assertNotEqual(self.eng.last("override"), "logo")

    def _relay(self, sf, level=0):
        class R:
            floor = 5000.0
            def silent_for(r): return sf
            def status(r): return {"silent_for": sf, "level_raw": level, "out_db": -20.0, "muted": False, "source": "desk"}
            def set_delay(r, ms): pass
            def set_quiet(r, on): pass
        r = R(); self.eng.show_audio = r; return r

    def test_the_quiet_follows_the_show_sound_relay_not_the_lights(self):
        self._logo(); self.app.reload_assets(); self.app.set_band("The Band")
        self.app.set_output("hdmi"); self.app.start_show()
        self.app.report(rep("a"), "1.2.3.4")
        self.audio.silent_for = 0.0                            # the lights hear kick/snare playing...
        self._relay(3.0)                                       # ...but mixer 7+8 has been quiet for 3 s
        self.app.tick(); self.t[0] += 0.1; self.app.report(rep("a"), "1.2.3.4"); self.app.tick()
        self.assertEqual(self.eng.last("override"), "logo")

    def test_no_relay_sound_falls_back_to_the_lights_clock(self):
        self._logo(); self.app.reload_assets(); self.app.set_band("The Band")
        self.app.set_output("hdmi"); self.app.start_show()
        self.app.report(rep("a"), "1.2.3.4")
        self._relay(None)                                      # nothing arriving from the mixer
        self.audio.silent_for = 3.0; self.app.tick()
        self.t[0] += 0.1; self.app.report(rep("a"), "1.2.3.4"); self.app.tick()
        self.assertEqual(self.eng.last("override"), "logo")

    def test_the_relay_gets_the_lights_quiet_line(self):
        r = self._relay(0.0)
        self.audio.meter = {"kick": 0, "snare": 0, "floor": 1234, "max": 20000}
        self.app.tick()
        self.assertEqual(r.floor, 1234.0)

    def test_the_meter_shows_the_show_sound_level_even_without_the_lights(self):
        self._relay(0.0, level=4321)
        m = self.app.state()["audio"]["meter"]
        self.assertEqual(m["level"], 43210)                                      # judged: the raw 4321 after the lights' fixed +20 dB
        self.assertAlmostEqual(-17.6, m["raw_db"], delta=0.1)                    # the raw input
        self.assertEqual(m["floor"], 5000)

    def test_the_meter_reads_the_raw_held_peak_and_the_line_on_the_same_raw_scale(self):
        """2026-12-03 (the owner): Sound in is the raw input, never lifted by our auto gain; the line is the lights' floor less their fixed +20 dB."""
        r = self._relay(0.0, level=50)
        st = r.status
        for gain in (0.0, 30.0):
            r.status = lambda g=gain: dict(st(), level_peak=1000, gain_db=g)
            m = self.app.state()["audio"]["meter"]
            self.assertAlmostEqual(-30.3, m["raw_db"], delta=0.1)                   # 1000 of 32767, whatever the auto gain does
            self.assertAlmostEqual(-36.3, m["line_db"], delta=0.1)                  # 5000 = -16.3 dB judged, -20 dB lights gain
            self.assertEqual(10000, m["level"])                                     # the judged level, in the lights' units like floor

    def test_without_the_relay_the_lights_levels_are_lowered_by_their_gain_to_be_raw(self):
        self.audio.meter = {"kick": 3277, "snare": 100, "floor": 3277, "max": 20000}        # -20 dB in the lights' units
        m = self.app.state()["audio"]["meter"]
        self.assertAlmostEqual(-40.0, m["raw_db"], delta=0.1); self.assertAlmostEqual(-40.0, m["line_db"], delta=0.1)

    def test_the_quiet_is_judged_on_the_raw_peak_before_any_auto_gain(self):
        """2026-12-03 (the owner): "the threshold for auto backdrop has to be PRE gain because the varying gain would mess that up"."""
        r = self._relay(0.0)
        peak, gain = [400], [0.0]
        r.status = lambda: {"silent_for": 0.0, "level_raw": 0, "level_peak": peak[0], "gain_db": gain[0], "out_db": -20.0, "muted": False, "source": "desk"}
        for g in (0.0, 10.0, 30.0):
            gain[0] = g; self.app._rq_at = None; peak[0] = 400
            self.app._relay_quiet(); self.t[0] += 3
            self.assertGreaterEqual(self.app._relay_quiet(), 2.9, "400 x 10 = 4000 is under the 5000 line at auto gain +%s" % g)
            peak[0] = 600; self.t[0] += 0.2
            self.assertEqual(0.0, self.app._relay_quiet(), "600 x 10 = 6000 is over it at auto gain +%s" % g)

    def _sf_quiet(self):
        self._logo(); self.app.reload_assets(); self.app.set_band("The Band")
        self.app.set_output("hdmi"); self.app.start_show()
        for pid in ("a", "b"):
            self.app.report(rep(pid), "1.2.3.4")
        self.audio.online = True; self.audio.silent_for = 0.0; self.app.tick()
        self.t[0] += 3; self.audio.silent_for = 3.0; self.app.report(rep("a"), "1.2.3.4"); self.app.report(rep("b"), "1.2.3.4"); self.app.tick()
        self.assertEqual("logo", self.eng.last("override"))

    def _gap(self, seconds, step=0.25):
        """The lights' /state stops answering: after 3 s the feed reads as unknown (no levels, no silent_for, offline)."""
        self.audio.online = False; self.audio.silent_for = None; self.audio.v = ([], None)
        for _ in range(int(seconds / step)):
            self.t[0] += step; self.app.report(rep("a"), "1.2.3.4"); self.app.report(rep("b"), "1.2.3.4"); self.app.tick()

    def test_a_pause_in_the_lights_feed_during_the_quiet_does_not_flash_a_camera(self):
        """Session 3, the blips in the silence: a short stall of the lights' /state used to read as 'not quiet' at once, so the
        program cut to a camera until the lights answered again, then went back to the backdrop."""
        self._sf_quiet()
        n = len(self.eng.calls)
        self._gap(3.0)
        self.audio.online = True; self.audio.silent_for = 9.0; self.audio.v = ([0.0] * 4, True)
        self.t[0] += 0.25; self.app.tick()
        self.assertNotIn(("override", None), self.eng.calls[n:])                     # the backdrop never left
        self.assertEqual("logo", self.eng.last("override"))

    def test_a_lights_feed_that_stays_away_gives_the_cameras_back(self):
        self._sf_quiet()
        self._gap(10.0)
        self.assertIsNone(self.eng.last("override"))                                  # no word for long: never claim the quiet

    def test_the_music_coming_back_after_a_pause_in_the_feed_still_wakes_at_once(self):
        self._sf_quiet()
        self._gap(2.0)
        self.audio.online = True; self.audio.silent_for = 0.0; self.audio.v = ([0.4] * 4, False)
        for _ in range(2):
            self.t[0] += 0.1; self.app.tick()
        self.assertIsNone(self.eng.last("override"))

    def test_a_tap_under_the_logo_shows_that_phone_right_away(self):
        self._quiet_with_a_phone()
        self.app.pick("b")
        self.assertIsNone(self.eng.last("override"))
        self.assertEqual(self.eng.last("pick"), "b")

    def test_manual_with_auto_backdrop_shows_the_backdrop_in_the_quiet(self):
        self._quiet_with_a_phone()
        self.app.set_control("manual"); self._quiet_ticks(2)
        self.assertEqual("logo", self.eng.last("override"))
        self.assertTrue(self.app.state()["auto_logo"])

    def test_tapping_the_logo_puts_it_on_even_with_music(self):
        self._logo(); self.app.reload_assets(); self.app.set_band("The Band")
        self.app.pick("logo")
        self.assertEqual(self.eng.last("override"), "logo")
        self.t[0] += 1; self.app.tick()
        self.assertEqual(self.eng.last("override"), "logo")

    def test_tapping_the_logo_without_a_logo_is_refused(self):
        with self.assertRaises(ValueError):
            self.app.pick("logo")

    def test_silence_without_a_logo_changes_nothing(self):
        self.audio.v = ([0.0] * 4, True)
        for _ in range(8):
            self.t[0] += 1; self.app.tick()
        self.assertFalse([c for c in self.eng.calls if c == ("override", "logo")])

    def test_smart_control_picks_the_angle_with_the_loud_channel(self):
        for pid in ("a", "b"):
            self.app.report(rep(pid), "1.2.3.4")
        self.app.set_angle("a", {"audio_channels": [0]}); self.app.set_angle("b", {"audio_channels": [1]})
        self.live("a", "b")
        self.app.set_control("smart")
        self.audio.v = ([0.05, 0.9, 0, 0], False)
        for _ in range(5):
            self.t[0] += 1; self.app.tick()
        self.assertEqual(self.eng.last("pick"), "b")
        self.audio.v = ([0.9, 0.05, 0, 0], False)
        for _ in range(6):
            self.t[0] += 1; self.app.report(rep("a"), "1.2.3.4"); self.app.report(rep("b"), "1.2.3.4"); self.app.tick()
        self.assertEqual(self.eng.last("pick"), "a")

    def test_an_angle_kept_out_of_the_stream_leaves_the_air_and_a_tap_cannot_put_it_back(self):
        """the owner: "Keep out of the Stream" for a camera that fell over, or a niche angle: it keeps recording, auto never
        picks it. 2026-11-25: it also drops the phone's live encode (record only), so there is no picture for a tap to show."""
        self.app.set_output("hdmi"); self.app.start_show()
        for pid in ("a", "b"):
            self.app.report(rep(pid), "1.2.3.4")
        self.app.tick(); self.assertEqual(self.eng.last("pick"), "a")
        self.app.set_angle("a", {"enabled": False})
        self.assertIn("a", self.eng.defined)                                          # still there, for a tap
        self.app.report(rep("b"), "1.2.3.4"); self.app.tick()
        self.assertEqual(self.app.state()["director"]["target"], "b")                 # off the air at once
        self.t[0] += 1.5; self.app.report(rep("b"), "1.2.3.4"); self.app.tick()     # after the make-before-break overlap
        r = self.app.report(rep("a"), "1.2.3.4")
        self.assertFalse(r["stream"]); self.assertTrue(r["record"])
        with self.assertRaises(ValueError):
            self.app.pick("a")                                                        # no live picture to show
        self.assertFalse(self.app.report(rep("a"), "1.2.3.4")["stream"])

    def test_state_has_phone_diagnostics_and_alerts(self):
        self.app.report(rep("a", battery_pct=5, tilt_deg=40), "1.2.3.4")
        a = self.app.state()["angles"][0]
        self.assertEqual({x["kind"] for x in a["phone"]["alerts"]}, {"battery", "tipped"})
        self.assertEqual(self.app.state()["alert_count"], 2)

    def test_angled_correctly_makes_the_phones_current_tilt_the_right_one(self):
        self.app.report(rep("a", tilt_deg=40), "1.2.3.4")
        self.assertIn("tipped", {x["kind"] for x in self.app.state()["angles"][0]["phone"]["alerts"]})
        self.app.set_angle("a", {"tilt_here": True})
        a = self.app.state()["angles"][0]
        self.assertEqual([], [x for x in a["phone"]["alerts"] if x["kind"] == "tipped"])
        self.assertEqual(0, a["phone"]["tilt_deg"])
        self.app.report(rep("a", tilt_deg=70), "1.2.3.4")                      # tipped further, 30 deg from the new reference
        self.assertIn("tipped", {x["kind"] for x in self.app.state()["angles"][0]["phone"]["alerts"]})

    def test_a_screen_share_takes_no_mixer_channels(self):
        self.app.report(rep("a"), "1.2.3.4")
        self.app.set_angle("a", {"audio_channels": [1]}); self.assertEqual([1], self.app.s["angles"]["a"]["audio_channels"])
        self.app.s["angles"]["a"]["screen"] = True
        self.app.set_angle("a", {"audio_channels": [2, 3]})
        self.assertEqual([1], self.app.s["angles"]["a"]["audio_channels"])

    def test_stop_sharing_takes_a_shared_screen_off_and_tells_the_page_to_stop(self):
        """2026-12-11 (the owner): a Stop sharing button for a shared screen, on its tile and in its settings."""
        self.app.report(rep("a"), "1.2.3.4")
        with self.assertRaises(ValueError):
            self.app.stop_sharing("a")                                                # a phone is not a shared screen
        self.app.s["angles"]["a"].update(screen=True, guest=True)
        self.assertTrue(self.app.stop_sharing("a"))
        self.assertNotIn("a", self.app.s["angles"])
        r = self.app._guest_report({"id": "a"})
        self.assertTrue(r["booted"]); self.assertIn("stopped", r["why"].lower())      # the share page hears it on its next report and stops
        self.assertFalse(self.app.stop_sharing("a"))                                  # already gone: nothing to do

    def test_angled_correctly_needs_a_reported_tilt(self):
        self.app.report(rep("a"), "1.2.3.4")
        self.app.registry._last["a"].pop("tilt_deg", None)
        with self.assertRaises(ValueError):
            self.app.set_angle("a", {"tilt_here": True})

    def test_phone_that_never_reported_has_no_phone_block(self):
        self.app.set_angle("x", {"name": "Ghost"})
        self.assertIsNone(self.app.state()["angles"][0]["phone"])

    def test_bad_settings_file_falls_back_to_defaults(self):
        open(self.path, "w").write("{not json")
        app = App(self.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir, now=lambda: 0)
        self.assertEqual(app.state()["angles"], [])


class AudioCheckTests(unittest.TestCase):
    """2026-11-24: the the mixer's USB was out for two shows and nothing said so; the show sound sat at -24 dBFS and kept going 'quiet'."""
    class MT:
        def __init__(self): self.received = 0; self.running = False
        def start(self, folder): self.running = True; return ""
        def stop(self): self.running = False
        def status(self): return {"running": self.running, "received": self.received, "channels": list(range(1, 33)) if self.received else [],
                                  "gaps": 0, "drops": 0, "stopped": None}

    class Relay:
        floor = 1525.0
        def __init__(self): self.level_raw = 0; self.src = "desk"
        def __getattr__(self, name): return lambda *a, **k: None              # set_delay, set_quiet, ...: not what is tested here
        def status(self): return {"source": self.src, "level_raw": self.level_raw, "out_db": -120.0, "muted": False}

    def setUp(self):
        self.t = [1000.0]; self.dir = tempfile.mkdtemp()
        self.eng = FakeEngine(); self.eng.show_audio = self.Relay()
        self.eng.recorder = type("R", (), {"dir": self.dir, "show": "x", "root": self.dir})()
        self.app = App(os.path.join(self.dir, "s.json"), self.eng, Registry(now=lambda: self.t[0]), FakeAudio(), assets_dir=self.dir,
                       now=lambda: self.t[0], srt_base=9000)
        self.app.multitrack = self.MT()

    def check(self):
        return self.app.state()["audio_check"]

    def test_nothing_is_said_when_no_show_is_on(self):
        self.assertIsNone(self.check())

    def test_there_is_no_audio_on_the_mac_choice_any_more(self):
        """2026-12-03 (the owner: recording follows what is plugged in, "Nothing" for a control): the button, setting and endpoint are gone."""
        self.assertFalse(hasattr(self.app, "set_audio_on_mac"))
        self.assertNotIn("audio_on_mac", DEFAULTS)
        self.assertNotIn("audio_on_mac", self.app.state())
        self.app.start_show()
        self.assertNotIn("audio_on_mac", next(iter(self.app.s["sets"].values())))

    def test_the_multitrack_always_starts_and_a_two_channel_input_is_recorded_by_it_too(self):
        """The recorder only makes files when audio arrives: nothing plugged in = no files, no alarm of its own."""
        self.app.start_show()
        self.assertTrue(self.app.multitrack.running)

    def test_the_dead_channel_check_protects_the_stream_pair_of_the_input_in_use_when_the_show_starts(self):
        """2026-12-03: on USB Aux the stream is channels 1+2, which are the whole recording: the 50 dB check must never trash them."""
        from vsapp import audio_map as am
        self.app.audio_map = lambda: dict(am.defaults(), roles={"stream": [1, 2], "beat": [1, 2]})
        self.app.start_show()
        self.assertEqual((1, 2), tuple(self.app.multitrack.protect))
        self.app.stop_show(); self.t[0] += 600
        self.app.audio_map = lambda: dict(am.defaults(), roles={"stream": [7, 8], "beat": [9, 10]})
        self.app.start_show()
        self.assertEqual((7, 8), tuple(self.app.multitrack.protect))        # back on the mixer: its show mix

    def test_a_set_from_before_that_said_audio_on_the_mac_still_explains_itself_in_files(self):
        html = open(os.path.join(os.path.dirname(__file__), "..", "ui", "index.html"), encoding="utf-8").read()
        self.assertNotIn("audiomacbtn", html)
        self.assertNotIn("/api/audio_on_mac", html)
        self.assertIn("recorded straight to the Mac", html)           # the old sets' Files line, reworded
        self.assertNotIn("Desk audio", html)

    def test_desk_channels_arriving_is_one_green_line(self):
        self.app.start_show()
        self.app.multitrack.received = 500; self.t[0] += 1; self.check()
        self.app.multitrack.received = 900; self.t[0] += 1
        c = self.check()
        self.assertTrue(c["desk"]["ok"]); self.assertIn("32", c["desk"]["text"])

    def test_nothing_ever_arriving_says_nothing(self):
        """2026-12-03 (the owner): nothing plugged in is not a fault, so no "No mixer channels arriving" alarm."""
        self.app.start_show()
        self.check(); self.t[0] += 60
        c = self.check()
        self.assertNotIn("desk", c)

    def test_channels_that_were_arriving_and_then_stop_for_5_s_are_red_and_say_what_to_check(self):
        self.app.start_show()
        self.app.multitrack.received = 500; self.t[0] += 1; self.check()
        self.t[0] += 6
        c = self.check()
        self.assertFalse(c["desk"]["ok"]); self.assertIn("mixer", c["desk"]["text"])

    def test_a_show_sound_that_never_gets_well_over_the_quiet_line_says_turn_it_up(self):
        self.app.start_show()
        self.eng.show_audio.level_raw = 200                        # -44 dBFS peaks, +20 dB lights gain: still under twice the 1525 line
        for _ in range(12):
            self.t[0] += 1; c = self.check()
        self.assertFalse(c["sound"]["ok"]); self.assertIn("turn up", c["sound"]["text"])
        self.eng.show_audio.level_raw = 12000
        self.t[0] += 1
        self.assertTrue(self.check()["sound"]["ok"])

    def test_the_words_never_say_desk_and_name_the_mixers_stream_pair(self):
        self.app.start_show()
        self.app.multitrack.received = 500; self.t[0] += 1; self.check()
        self.t[0] += 6
        c = self.check()
        self.eng.show_audio.level_raw = 200
        for _ in range(12):
            self.t[0] += 1; c = self.check()
        self.assertNotIn("desk", (c["desk"]["text"] + c["sound"]["text"]).lower())
        self.assertIn("USB 1-2", c["sound"]["text"])                      # a mixer with no saved list streams its main mix

    def test_a_2_channel_input_has_no_multitrack_to_miss_and_is_named_when_low(self):
        """2026-12-02: on USB Aux (or any 2-channel input) there are no mixer channels to wait for."""
        self.app.audio.meter = {"kick": 0, "snare": 0, "floor": 1525, "max": 20000, "card": "USB Aux", "card_channels": 2}
        self.app.start_show()
        self.check(); self.t[0] += 6
        self.eng.show_audio.level_raw = 200
        for _ in range(12):
            self.t[0] += 1; c = self.check()
        self.assertNotIn("desk", c)
        self.assertIn("USB Aux", c["sound"]["text"])


if __name__ == "__main__":
    unittest.main()


class PhotoLadderTests(unittest.TestCase):
    """Tile photos: every second while an iPad has the control room open, the slow per-angle rate when nobody is looking."""
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.t = [1000.0]
        self.app = App(os.path.join(self.dir, "s.json"), FakeEngine(), Registry(now=lambda: self.t[0]), FakeAudio(),
                       assets_dir=self.dir, now=lambda: self.t[0], srt_base=9000)

    def every(self, pid="a"):
        return self.app.report(rep(pid, streaming=False), "1.2.3.4")["snapshot_every"]

    def test_idle_default_is_30_seconds(self):
        self.assertEqual(self.every(), 30)

    def test_one_second_while_an_ipad_watches(self):
        self.app.saw_viewer()
        self.assertEqual(self.every(), 1)

    def test_back_to_slow_a_few_seconds_after_the_ipad_goes_away(self):
        self.app.saw_viewer()
        self.t[0] += 7
        self.assertEqual(self.every(), 30)

    def test_an_old_per_angle_photo_setting_is_ignored(self):
        self.every()
        self.app.set_angle("a", {"snapshot_every": 0})
        self.assertEqual(self.every(), 30)
        self.app.saw_viewer()
        self.assertEqual(self.every(), 1)

    def test_state_reports_the_rate_in_use(self):
        self.every()
        self.app.saw_viewer()
        self.assertEqual(self.app.state()["photo_every"], 1)

    def test_an_ipad_opening_wakes_a_waiting_poll(self):
        self.every()
        out = {}
        th = threading.Thread(target=lambda: out.setdefault("r", self.app.poll(rep("a", streaming=False), "1.2.3.4", wait=3.0)))
        t0 = time.monotonic(); th.start(); time.sleep(0.1)
        self.app.saw_viewer()
        th.join(3)
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(out["r"]["snapshot_every"], 1)


def guest(pid="guest-ab12", **kw):
    r = {"id": pid, "guest": True, "model": "Ana", "streaming": True, "feature": False}
    r.update(kw); return r


class ForgetPhoneTests(unittest.TestCase):
    """A phone that is gone for good (a test phone, a lost one) can be taken off the list; one that is online, a guest or the USB camera cannot."""
    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.t = [1000.0]
        self.eng = FakeEngine()
        self.path = os.path.join(self.dir, "s.json")
        self.app = App(self.path, self.eng, Registry(now=lambda: self.t[0]), FakeAudio(), assets_dir=os.path.join(self.dir, "assets"),
                       now=lambda: self.t[0], srt_base=9000)
        self.app.report(rep("a"), "1.2.3.4"); self.app.report(rep("b"), "1.2.3.4")

    def test_an_offline_phone_can_be_forgotten_and_stays_forgotten(self):
        self.t[0] += 600; self.app.report(rep("a"), "1.2.3.4")                # "a" keeps calling; "b" has been silent for ten minutes
        self.assertTrue(self.app.forget_angle("b"))
        self.assertEqual(["a"], [x["id"] for x in self.app.state()["angles"]])
        with open(self.path) as fh:
            self.assertEqual(["a"], list(json.load(fh)["angles"]))

    def test_a_phone_that_is_online_is_not_forgotten(self):
        self.assertFalse(self.app.forget_angle("b"))
        self.assertEqual(2, len(self.app.state()["angles"]))

    def test_guests_the_usb_camera_and_strangers_are_not_forgotten_this_way(self):
        self.app.report(guest("guest-ab12"), "1.2.3.4")
        self.assertFalse(self.app.forget_angle("guest-ab12")); self.assertFalse(self.app.forget_angle("usb")); self.assertFalse(self.app.forget_angle("nobody"))

    def test_the_port_of_a_forgotten_phone_is_free_for_the_next_one(self):
        self.t[0] += 600; self.app.report(rep("a"), "1.2.3.4")
        port = self.app.s["angles"]["b"]["port"]; self.app.forget_angle("b")
        self.app.report(rep("c"), "1.2.3.4")
        self.assertEqual(port, self.app.s["angles"]["c"]["port"])


class AddressReplyTests(unittest.TestCase):
    """The Pi tells each phone every address it answers on, so a phone that has connected once can find the Pi on either network."""
    def setUp(self):
        import vsapp.net as net
        self.net, self.real = net, net.local_ips
        self.calls = [0]
        def fake():
            self.calls[0] += 1
            return ["192.168.8.161", "192.168.68.53"]
        net.local_ips = fake                                          # only the addresses are needed (no Wi-Fi name lookups under the app's lock)
        self.addCleanup(lambda: setattr(net, "local_ips", self.real))
        self.dir = tempfile.mkdtemp(); self.t = [1000.0]
        self.app = App(os.path.join(self.dir, "s.json"), FakeEngine(), Registry(now=lambda: self.t[0]), FakeAudio(), assets_dir=os.path.join(self.dir, "assets"),
                       now=lambda: self.t[0], srt_base=9000)
        self.app.host_name = "raspberrypi"

    def addresses(self):
        return self.app.report(rep("a"), "192.168.8.161")["addresses"]

    def test_every_network_the_pi_is_on_and_its_names_are_in_the_reply(self):
        self.app.public_port = 80
        self.assertEqual(["http://192.168.8.161", "http://192.168.68.53", "http://raspberrypi.local"], self.addresses())

    def test_a_port_other_than_80_is_part_of_the_address(self):
        self.app.public_port = None; self.app.http_port = 9200
        got = self.addresses()
        self.assertEqual(["http://192.168.8.161:9200", "http://192.168.68.53:9200"], got[:2])

    def test_the_networks_are_asked_about_at_most_every_ten_seconds(self):
        self.addresses(); self.addresses(); self.assertEqual(1, self.calls[0])
        self.t[0] += 11; self.addresses(); self.assertEqual(2, self.calls[0])

    def test_a_network_joined_later_shows_up_in_the_next_reply(self):
        self.addresses()
        self.net.local_ips = lambda: ["192.168.8.161"]
        self.t[0] += 11
        self.assertNotIn("http://192.168.68.53", self.addresses())

    def test_guests_are_not_told_the_pi_s_addresses(self):
        self.app.start_show()
        self.assertNotIn("addresses", self.app.report({"id": "guest-ab12", "guest": True, "model": "Ana"}, "1.2.3.4"))


class GuestTests(unittest.TestCase):
    """0.19c: a browser on /join is a 'phone' that only films (no 4K file); its camera reaches us through MediaMTX."""
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.t = [1000.0]
        self.eng = FakeEngine(); self.audio = FakeAudio()
        self.path = os.path.join(self.dir, "settings.json")
        self.app = App(self.path, self.eng, Registry(now=lambda: self.t[0]), self.audio, assets_dir=os.path.join(self.dir, "assets"),
                       now=lambda: self.t[0], srt_base=9000)
        self.app.set_output("hdmi"); self.app.start_show()
        self.app.report(rep("a"), "1.2.3.4")

    def later(self, s):
        for _ in range(int(s * 4)):
            self.t[0] += 0.25
            self.app.tick()

    def test_a_guest_gets_an_angle_read_from_mediamtx_and_no_srt_port(self):
        self.app.report(guest(), "1.2.3.4")
        self.assertEqual(("guest", None, "rtsp://127.0.0.1:8554/guest-ab12"), self.eng.defined["guest-ab12"])
        a = [x for x in self.app.state()["angles"] if x["id"] == "guest-ab12"][0]
        self.assertTrue(a["guest"]); self.assertEqual("Ana", a["name"])

    def test_a_guest_reply_has_no_recording_and_no_stream_target(self):
        r = self.app.report(guest(), "1.2.3.4")
        self.assertNotIn("record", r); self.assertNotIn("stream_to", r)
        self.assertFalse(r["featured"]); self.assertFalse(r["on_air"]); self.assertTrue(r["show"])
        self.assertEqual([], [c for c in r["commands"] if c["cmd"] == "rec_start"])

    def test_the_ipad_can_zoom_a_guest_and_the_guest_hears_it_once(self):
        self.app.report(guest(), "1.2.3.4")
        self.app.command("guest-ab12", {"cmd": "zoom", "value": 2.0})
        r = self.app.report(guest(), "1.2.3.4")
        self.assertEqual([{"cmd": "zoom", "value": 2.0}], r["commands"])
        self.assertEqual([], self.app.report(guest(), "1.2.3.4")["commands"])

    def test_hold_to_zoom_on_an_on_air_guest_sends_it_a_crop(self):
        self.app.report(guest(feature=True), "1.2.3.4")          # on air by Feature me
        self.app.report(guest(feature=True), "1.2.3.4")          # ...and landed
        self.app.zoom(0.25, 0.75)
        cmds = self.app.report(guest(feature=True), "1.2.3.4")["commands"]
        crops = [c for c in cmds if c["cmd"] == "crop"]
        self.assertEqual(1, len(crops))
        self.assertEqual((0.25, 0.75, 2.0), (crops[0]["x"], crops[0]["y"], crops[0]["scale"]))

    def test_a_guest_is_told_what_level_is_once_per_show_like_a_phone(self):
        r = self.app.report(guest(), "1.2.3.4")
        self.assertEqual([{"cmd": "level"}], [c for c in r["commands"] if c["cmd"] == "level"])
        self.assertEqual([], [c for c in self.app.report(guest(), "1.2.3.4")["commands"] if c["cmd"] == "level"])
        self.app.guest_leave("guest-ab12")                         # comes back (page reloaded): level again
        self.assertEqual(1, len([c for c in self.app.report(guest(), "1.2.3.4")["commands"] if c["cmd"] == "level"]))

    def test_the_show_tag_names_the_current_show_then_the_last_one_and_is_none_before_any(self):
        self.app.stop_show(); self.app._show_t0 = None
        self.assertIsNone(self.app.show_tag())
        self.app.start_show(); tag = self.app.show_tag(); self.assertRegex(tag, r"^\d{8}-\d{6}$")
        self.app.stop_show(); self.assertEqual(tag, self.app.show_tag())

    def test_a_guest_is_not_told_level_while_no_show_is_on(self):
        self.app.stop_show()
        self.assertEqual([], [c for c in self.app.report(guest(), "1.2.3.4")["commands"] if c["cmd"] == "level"])

    def test_a_guests_battery_and_tipped_warnings_reach_the_ipad_but_not_phone_only_ones(self):
        self.app.report(guest(battery_pct=8, charging=False, tilt_deg=60), "1.2.3.4")
        a = [x for x in self.app.state()["angles"] if x["id"] == "guest-ab12"][0]
        kinds = {x["kind"] for x in a["phone"]["alerts"]}
        self.assertEqual({"battery", "tipped"}, kinds)             # no "not recording", no storage, no heat for a browser

    def test_a_guest_who_left_is_forgotten_by_the_level_memory(self):
        self.app.report(guest(), "1.2.3.4"); self.app.guest_leave("guest-ab12")
        self.assertNotIn("guest-ab12", self.app._leveled)

    def test_a_guest_only_ever_gets_camera_commands(self):
        self.app.report(guest(), "1.2.3.4")
        for c in ("purge", "delete", "rec_start", "rec_stop"):
            self.app.registry.queue("guest-ab12", {"cmd": c})
        self.app.command("guest-ab12", {"cmd": "zoom", "value": 1.0})
        cmds = self.app.report(guest(), "1.2.3.4")["commands"]
        self.assertEqual(["zoom"], [c["cmd"] for c in cmds])

    def test_a_long_poll_for_a_guest_wakes_when_the_ipad_zooms(self):
        self.app.report(guest(), "1.2.3.4")
        out = {}
        th = threading.Thread(target=lambda: out.update(r=self.app.poll(guest(), "1.2.3.4", wait=5)))
        th.start(); time.sleep(0.2)
        self.app.command("guest-ab12", {"cmd": "zoom", "value": 3.0})
        th.join(2)
        self.assertFalse(th.is_alive())
        self.assertEqual([{"cmd": "zoom", "value": 3.0}], out["r"]["commands"])

    def test_commands_queued_for_a_guest_who_left_do_not_reach_the_next_guest(self):
        self.app.report(guest(), "1.2.3.4")
        self.app.command("guest-ab12", {"cmd": "zoom", "value": 2.0})
        self.assertTrue(self.app.guest_leave("guest-ab12"))
        r = self.app.report(guest(), "1.2.3.4")                  # the same id comes back
        self.assertEqual([], [c for c in r["commands"] if c["cmd"] == "zoom"])

    def test_a_guest_reports_its_zoom_range_so_the_ipad_only_offers_what_it_can_do(self):
        self.app.report(guest(zoom=1.0, zoom_min=1.0, zoom_max=3.0), "1.2.3.4")
        a = [x for x in self.app.state()["angles"] if x["id"] == "guest-ab12"][0]
        self.assertEqual((1.0, 1.0, 3.0), (a["phone"]["zoom"], a["phone"]["zoom_min"], a["phone"]["zoom_max"]))

    def test_auto_never_picks_a_guest(self):
        self.app.report(rep("b"), "1.2.3.4"); self.app.report(guest(), "1.2.3.4")
        for _ in range(8):
            self.later(self.app.s["interval"])
            for p in ("a", "b"):
                self.app.report(rep(p), "1.2.3.4")
            self.app.report(guest(), "1.2.3.4")
        self.assertNotIn("guest-ab12", [c[1] for c in self.eng.calls if c[0] == "pick"])

    def test_feature_me_lasts_one_auto_change_time_then_waits_one_more(self):
        n = self.app.s["interval"]
        r = self.app.report(guest(feature=True), "1.2.3.4")
        self.assertTrue(r["featured"]); self.assertTrue(r["on_air"])
        self.assertEqual("guest-ab12", self.eng.last("pick"))
        self.assertAlmostEqual(n, r["feature_left"], delta=0.5)
        self.later(n + 0.5)
        r = self.app.report(guest(feature=True), "1.2.3.4")          # the page has not noticed yet
        self.assertFalse(r["featured"]); self.assertEqual("a", self.eng.last("pick"))
        self.assertGreater(r["again_in"], 0)
        r = self.app.report(guest(feature=False), "1.2.3.4")
        r = self.app.report(guest(feature=True), "1.2.3.4")            # pressed again too soon: nothing
        self.assertFalse(r["featured"])
        self.later(n)
        self.app.report(guest(feature=False), "1.2.3.4")
        r = self.app.report(guest(feature=True), "1.2.3.4")
        self.assertTrue(r["featured"]); self.assertEqual(0, r["again_in"])

    def test_feature_me_is_refused_while_the_backdrop_shows_and_says_why_without_a_wait(self):
        # the owner, 2026-11-22: the backdrop on means no video, "definitely no random streamers"; the iPad can still pick anyone
        d = os.path.join(self.dir, "assets", "The Band", "logos"); os.makedirs(d, exist_ok=True)
        open(os.path.join(d, "logo.ts"), "wb").write(b"x"); self.app.reload_assets(); self.app.set_band("The Band")
        self.app.report(guest(), "1.2.3.4")
        self.app.pick("logo")
        r = self.app.report(guest(feature=True), "1.2.3.4")
        self.assertFalse(r["featured"]); self.assertTrue(r["backdrop"])
        self.assertEqual(0, r["again_in"])                              # turned down is not a turn used
        self.assertNotEqual("guest-ab12", self.eng.last("pick"))
        self.app.pick("guest-ab12")                                     # the director can still put the guest up
        r = self.app.report(guest(feature=False), "1.2.3.4")
        self.assertFalse(r["backdrop"])

    def test_with_no_phone_to_show_the_guest_is_not_told_the_backdrop_is_on(self):
        # nothing else to show (a guests-only show) puts the logo up, but that is not the backdrop rule: Feature me must still work
        self.t[0] += 60                                                 # phone "a" went quiet long ago: only the guest is left
        r = self.app.report(guest(), "1.2.3.4"); r = self.app.report(guest(), "1.2.3.4")
        self.assertTrue(self.app._decision.logo)                        # the logo is up because nothing else is
        self.assertFalse(r["backdrop"])
        self.assertTrue(self.app.report(guest(feature=True), "1.2.3.4")["featured"])

    def test_a_guest_holding_the_phone_upright_is_never_on_the_big_screen(self):
        # the owner, 2026-11-22: no vertical guest video; the page stops sending until the phone is sideways again
        r = self.app.report(guest(feature=True, landscape=False), "1.2.3.4")
        self.assertFalse(r["featured"]); self.assertNotEqual("guest-ab12", self.eng.last("pick"))
        self.app.report(guest(feature=False, landscape=True), "1.2.3.4")
        r = self.app.report(guest(feature=True, landscape=True), "1.2.3.4")
        self.assertTrue(r["featured"]); self.assertEqual("guest-ab12", self.eng.last("pick"))
        self.app.report(guest(feature=True, landscape=False), "1.2.3.4")       # turned upright while on air: off at once
        self.assertNotEqual("guest-ab12", self.eng.last("pick"))
        self.app.pick("guest-ab12")
        self.assertNotEqual("guest-ab12", self.eng.last("pick"))                # not even the director can put it up

    def test_an_unlimited_guest_stays_on_air_past_the_time_and_can_go_again_at_once(self):
        n = self.app.s["interval"]
        self.app.report(guest(), "1.2.3.4"); self.app.set_angle("guest-ab12", {"unlimited": True})
        r = self.app.report(guest(feature=True), "1.2.3.4")
        self.assertTrue(r["featured"]); self.assertTrue(r["unlimited"]); self.assertEqual(0, r["feature_left"])
        for _ in range(5):
            self.later(n + 0.5); r = self.app.report(guest(feature=True), "1.2.3.4")
        self.assertTrue(r["featured"]); self.assertTrue(r["on_air"])                      # five times the normal turn, still there
        r = self.app.report(guest(feature=False), "1.2.3.4")
        self.assertEqual(0, r["again_in"])
        self.assertTrue(self.app.report(guest(feature=True), "1.2.3.4")["featured"])       # no wait before the next turn

    def test_unlimited_is_per_guest_off_by_default_and_the_ipad_can_see_and_clear_it(self):
        self.app.report(guest(), "1.2.3.4"); self.app.report(guest("guest-zz99", model="Bo"), "1.2.3.4")
        self.assertFalse(self.app.report(guest(), "1.2.3.4")["unlimited"])
        self.app.set_angle("guest-zz99", {"unlimited": True})
        ang = {x["id"]: x for x in self.app.state()["angles"]}
        self.assertEqual((False, True), (ang["guest-ab12"]["unlimited"], ang["guest-zz99"]["unlimited"]))
        self.app.set_angle("guest-zz99", {"unlimited": False})
        self.assertFalse(self.app.report(guest("guest-zz99", model="Bo"), "1.2.3.4")["unlimited"])

    def test_a_guest_is_kept_out_of_auto_until_put_in_rotation_and_that_is_separate_from_unlimited(self):
        self.app.report(guest(), "1.2.3.4")
        self.assertIn("guest-ab12", self.app._kept_out())
        self.app.set_angle("guest-ab12", {"in_rotation": True})
        self.assertNotIn("guest-ab12", self.app._kept_out())
        ang = {x["id"]: x for x in self.app.state()["angles"]}["guest-ab12"]
        self.assertEqual((True, False, False), (ang["in_rotation"], ang["unlimited"], ang["rotation_locked"]))
        self.app.set_angle("guest-ab12", {"unlimited": True, "in_rotation": False})
        self.assertIn("guest-ab12", self.app._kept_out()); self.assertTrue(self.app.report(guest(), "1.2.3.4")["unlimited"])

    def test_a_guest_tagged_with_an_instrument_is_in_rotation_and_cannot_be_switched_out(self):
        self.app.report(guest(), "1.2.3.4")
        self.app.s["angles"]["guest-ab12"]["instruments"] = ["drums"]
        self.app.set_angle("guest-ab12", {"in_rotation": False})
        self.assertNotIn("guest-ab12", self.app._kept_out())
        ang = {x["id"]: x for x in self.app.state()["angles"]}["guest-ab12"]
        self.assertEqual((True, True), (ang["in_rotation"], ang["rotation_locked"]))

    def test_an_unlimited_guest_is_still_cut_when_the_ipad_cuts_away_and_then_waits_nothing(self):
        self.app.report(guest(), "1.2.3.4"); self.app.set_angle("guest-ab12", {"unlimited": True})
        self.app.report(guest(feature=True), "1.2.3.4"); self.app.pick("a")
        r = self.app.report(guest(feature=True), "1.2.3.4")
        self.assertFalse(r["featured"]); self.assertEqual(0, r["again_in"])

    def test_a_busy_show_with_unlimited_normal_blocked_and_leaving_guests_never_gets_stuck(self):
        n = self.app.s["interval"]
        G = {"u": guest("guest-uu01", model="Una"), "n": guest("guest-nn02", model="Nia"), "b": guest("guest-bb03", model="Bea"), "l": guest("guest-ll04", model="Lou")}
        for g in G.values(): self.app.report(g, "1.2.3.4")
        self.app.set_angle("guest-uu01", {"unlimited": True}); self.app.set_angle("guest-bb03", {"enabled": False})
        for _ in range(12):                                            # a minute or two of everyone pressing Feature me and a phone put down
            self.later(n / 2)
            for k, g in G.items():
                if k == "l" and "guest-ll04" not in self.app.s["angles"]: continue
                self.app.report(dict(g, feature=True, tilt_deg=60 if k == "n" else 1), "1.2.3.4")
            self.app.report(rep("a"), "1.2.3.4"); self.app.tick()
        ang = {x["id"]: x for x in self.app.state()["angles"]}
        self.assertFalse(ang["guest-bb03"]["featured"]); self.assertNotIn("guest-bb03", self.app._guest_feat)       # a blocked guest never gets air
        self.assertTrue(any("held" in a["text"] for a in ang["guest-nn02"]["phone"]["alerts"]))                   # the put-down phone says so on the iPad
        self.assertFalse(any(a["kind"] == "tipped" for a in ang["guest-uu01"]["phone"]["alerts"]))
        self.assertTrue(self.app.guest_leave("guest-ll04"))                                                      # leaves mid-turn: nothing is left behind
        for d in (self.app._guest_feat, self.app._guest_wait, self.app._leveled):
            self.assertNotIn("guest-ll04", d)
        self.assertNotIn("guest-ll04", self.app.director.featured())
        air = self.app._airtime
        self.assertLessEqual(sum(air.values()), 12 * n / 2 + n)                                                  # airtime never counts more than the clock
        self.assertGreater(air.get("guest-uu01", 0), 0)

    def test_blocking_an_unlimited_guest_takes_them_off_the_big_screen_at_once(self):
        self.app.report(guest(), "1.2.3.4"); self.app.set_angle("guest-ab12", {"unlimited": True})
        self.assertTrue(self.app.report(guest(feature=True), "1.2.3.4")["featured"])
        self.app.set_angle("guest-ab12", {"enabled": False})
        self.assertNotIn("guest-ab12", self.app.director.featured())
        self.later(1); r = self.app.report(guest(feature=True), "1.2.3.4")
        self.assertFalse(r["featured"]); self.assertNotEqual("guest-ab12", self.eng.last("pick"))

    def test_the_ipads_logo_tap_ends_an_unlimited_guests_turn_and_puts_the_logo_on(self):
        d = os.path.join(self.dir, "assets", "The Band", "logos"); os.makedirs(d, exist_ok=True); open(os.path.join(d, "logo.ts"), "wb").write(b"x")
        self.app.reload_assets(); self.app.set_band("The Band")
        self.app.report(guest(), "1.2.3.4"); self.app.set_angle("guest-ab12", {"unlimited": True})
        self.assertTrue(self.app.report(guest(feature=True), "1.2.3.4")["featured"])
        self.app.pick("logo"); self.later(0.5)
        r = self.app.report(guest(feature=True), "1.2.3.4")
        self.assertFalse(r["featured"]); self.assertEqual("logo", self.eng.last("override"))     # the director has priority

    def test_a_blocked_guest_made_unlimited_is_still_just_blocked(self):
        self.app.report(guest(), "1.2.3.4"); self.app.set_angle("guest-ab12", {"enabled": False, "unlimited": True})
        self.assertFalse(self.app.report(guest(feature=True), "1.2.3.4")["featured"])

    def test_the_show_name_survives_a_restart_in_the_middle_of_a_show(self):
        tag = self.app.show_tag()
        again = App(self.path, FakeEngine(), Registry(now=lambda: self.t[0]), FakeAudio(), assets_dir=os.path.join(self.dir, "assets"),
                    now=lambda: self.t[0] + 500, srt_base=9000)
        self.assertTrue(again.s["show"]); self.assertEqual(tag, again.show_tag())

    def test_the_pi_recording_folder_and_the_guest_folder_share_one_show_name(self):
        self.assertEqual(self.app.show_tag(), self.eng.calls and [c for c in self.eng.calls if c[0] == "record_start"][-1][1])

    def test_guests_are_not_saved(self):
        self.app.report(guest(), "1.2.3.4")
        self.app.set_angle("a", {"name": "Horns"})
        with open(self.path) as fh:
            self.assertEqual(["a"], list(json.load(fh)["angles"]))

    def test_the_fifth_internet_guest_is_told_the_show_is_full(self):
        net = lambda i: {**guest(f"guest-{i}"), "remote": True}
        for i in range(4):
            self.assertTrue(self.app.report(net(i), "1.2.3.4")["ok"])
        r = self.app.report(net(9), "1.2.3.4")
        self.assertEqual((False, True), (r["ok"], r["full"]))
        self.assertNotIn("guest-9", self.eng.defined)
        self.assertTrue(self.app.report(net(0), "1.2.3.4")["ok"])              # those already in stay in
        self.assertFalse(self.app.guest_ok("guest-9")); self.assertTrue(self.app.guest_ok("guest-0"))

    def test_wifi_guests_have_their_own_bigger_cap(self):
        for i in range(8):
            self.assertTrue(self.app.report(guest(f"guest-w{i}"), "1.2.3.4")["ok"])
        r = self.app.report(guest("guest-w9"), "1.2.3.4")
        self.assertEqual((False, True), (r["ok"], r["full"]))

    def test_internet_and_wifi_guests_are_counted_apart(self):
        for i in range(8):
            self.app.report(guest(f"guest-w{i}"), "1.2.3.4")
        for i in range(4):                                                     # a full Wi-Fi crowd does not use up the internet seats
            self.assertTrue(self.app.report({**guest(f"guest-n{i}"), "remote": True}, "1.2.3.4")["ok"])
        self.assertFalse(self.app.report({**guest("guest-n9"), "remote": True}, "1.2.3.4")["ok"])

    def test_the_caps_can_be_changed(self):
        self.app.guest_max_remote = 1
        self.assertTrue(self.app.report({**guest("guest-n0"), "remote": True}, "1.2.3.4")["ok"])
        self.assertFalse(self.app.report({**guest("guest-n1"), "remote": True}, "1.2.3.4")["ok"])

    # --- the public door (steezysound through a tunnel): a master switch, off by default; a code is always needed through it
    def test_the_public_door_is_closed_on_a_fresh_install(self):
        self.assertFalse(self.app.public_open()); self.assertIs(False, self.app.state()["public_open"])

    def test_turning_the_public_door_on_makes_a_code_and_keeps_an_existing_one(self):
        self.app.set_public(True)
        code = self.app.s["film_code"]; self.assertGreaterEqual(len(code), 6); self.assertTrue(self.app.public_open())
        self.app.set_public(False); self.app.set_public(True)
        self.assertEqual(code, self.app.s["film_code"])
        self.app.set_film_code(True, "ilovetone"); self.assertEqual("ilovetone", self.app.s["film_code"])

    def test_the_public_switch_survives_a_restart(self):
        self.app.set_public(True)
        again = App(self.path, FakeEngine(), Registry(now=lambda: self.t[0]), FakeAudio(), assets_dir=os.path.join(self.dir, "assets"),
                    now=lambda: self.t[0], srt_base=9000)
        self.assertTrue(again.public_open())

    def test_turning_it_off_drops_internet_guests_and_only_them(self):
        self.app.report(guest("guest-wifi"), "1.2.3.4")
        self.app.report({**guest("guest-net1"), "remote": True}, "1.2.3.4")
        self.app.set_public(True); self.app.set_public(False)
        self.assertTrue(self.app.guest_ok("guest-wifi")); self.assertFalse(self.app.guest_ok("guest-net1"))
        self.assertNotIn("guest-net1", [a["id"] for a in self.app.state()["angles"]])
        self.assertIn("guest-wifi", [a["id"] for a in self.app.state()["angles"]])

    def test_no_code_set_means_open_on_the_wifi_but_closed_through_the_tunnel(self):
        self.app.s["film_code"] = ""
        self.assertTrue(self.app.film_code_ok(None)); self.assertTrue(self.app.film_code_ok("x"))
        self.assertFalse(self.app.film_code_ok(None, remote=True)); self.assertFalse(self.app.film_code_ok("anything", remote=True))

    def test_a_long_or_odd_code_is_just_wrong(self):
        self.app.set_film_code(True, "ilovetone")
        self.assertFalse(self.app.film_code_ok("x" * 5000)); self.assertFalse(self.app.film_code_ok("ilovetone" + "z" * 60))
        self.assertTrue(self.app.film_code_ok("ilovetone"))

    def test_too_many_wrong_codes_from_the_internet_lock_the_internet_for_five_minutes(self):
        self.app.set_film_code(True, "ilovetone")
        for i in range(30):
            self.assertFalse(self.app.film_code_ok(f"guess{i}", remote=True))
        self.assertFalse(self.app.film_code_ok("ilovetone", remote=True)); self.assertTrue(self.app.state()["code_locked"])
        self.t[0] += 301
        self.assertTrue(self.app.film_code_ok("ilovetone", remote=True)); self.assertFalse(self.app.state()["code_locked"])

    def test_the_lockout_never_touches_the_wifi_or_a_guest_already_in(self):
        self.app.set_film_code(True, "ilovetone")
        for i in range(60):
            self.app.film_code_ok(f"guess{i}", remote=True)
        self.assertTrue(self.app.code_locked())
        self.assertTrue(self.app.film_code_ok("ilovetone"))                              # the Wi-Fi: unaffected
        self.assertTrue(self.app.film_code_ok("ilovetone", remote=True, admitted=True))  # a guest already in keeps polling
        self.assertFalse(self.app.film_code_ok("wrong", remote=True, admitted=True))
        self.assertFalse(self.app.film_code_ok("ilovetone", remote=True))                # a stranger is still out

    def test_wrong_codes_on_the_wifi_never_lock_anyone(self):
        self.app.set_film_code(True, "ilovetone")
        for i in range(200):
            self.assertFalse(self.app.film_code_ok(f"old{i}"))                           # stale pages after a code change
        self.assertFalse(self.app.code_locked()); self.assertTrue(self.app.film_code_ok("ilovetone", remote=True))

    def test_a_new_code_or_closing_the_public_door_clears_the_lock(self):
        self.app.set_film_code(True, "ilovetone"); self.app.set_public(True)
        for i in range(30):
            self.app.film_code_ok(f"g{i}", remote=True)
        self.assertTrue(self.app.code_locked())
        self.app.set_film_code(True, "newword"); self.assertFalse(self.app.code_locked())
        for i in range(30):
            self.app.film_code_ok(f"g{i}", remote=True)
        self.app.set_public(False); self.assertFalse(self.app.code_locked())

    def test_a_code_is_letters_digits_and_underscore_only(self):
        for bad in ("a b", "x&y", "caf\u00e9", "a" * 65, "a=b", "../x"):
            with self.assertRaises(ValueError):
                self.app.set_film_code(True, bad)
        self.app.set_film_code(True, "Ilove_Tone9"); self.assertEqual("Ilove_Tone9", self.app.s["film_code"])

    def test_no_code_while_the_public_door_is_open_closes_the_door_too(self):
        self.app.set_public(True); self.app.report({**guest("guest-net1"), "remote": True}, "1.2.3.4")
        self.app.set_film_code(False)
        self.assertFalse(self.app.public_open()); self.assertFalse(self.app.guest_ok("guest-net1"))

    def test_right_codes_never_lock_anything(self):
        self.app.set_film_code(True, "ilovetone")
        for _ in range(200):
            self.assertTrue(self.app.film_code_ok("ilovetone"))

    def test_a_guest_kept_out_cannot_feature(self):
        self.app.report(guest(), "1.2.3.4")
        self.app.set_angle("guest-ab12", {"enabled": False})
        r = self.app.report(guest(feature=True), "1.2.3.4")
        self.assertFalse(r["featured"]); self.assertTrue(r["blocked"])
        self.assertEqual("a", self.eng.last("pick"))

    def test_a_gone_guest_is_forgotten(self):
        self.app.report(guest(), "1.2.3.4")
        self.later(61)
        self.assertNotIn("guest-ab12", self.eng.defined)
        self.assertNotIn("guest-ab12", [x["id"] for x in self.app.state()["angles"]])
        self.assertTrue(self.app.report(guest("guest-new"), "1.2.3.4")["ok"])

    def test_a_guest_is_told_how_long_they_were_on_the_big_screen(self):
        self.app.set_output("hdmi"); self.app.start_show()
        self.assertEqual(0, self.app.report(guest(), "1.2.3.4")["air_s"])
        self.app.report(guest(feature=True), "1.2.3.4")
        for _ in range(4):
            self.t[0] += 1; self.app.report(guest(feature=True), "1.2.3.4"); self.app.tick()
        r = self.app.report(guest(feature=True), "1.2.3.4")
        self.assertTrue(r["on_air"]); self.assertGreaterEqual(r["air_s"], 3)
        self.assertEqual(0, self.app.report(guest("guest-other"), "1.2.3.4")["air_s"])

    def test_closing_the_film_link_refuses_new_guests_but_keeps_the_ones_in(self):
        self.app.report(guest("guest-aaaa"), "1.2.3.4")
        self.assertTrue(self.app.state()["guests_open"])
        self.app.set_guests_open(False)
        self.assertFalse(self.app.state()["guests_open"])
        r = self.app.report(guest("guest-bbbb"), "1.2.3.4")
        self.assertFalse(r["ok"]); self.assertTrue(r["closed"])
        self.assertNotIn("guest-bbbb", [a["id"] for a in self.app.state()["angles"]])
        self.assertTrue(self.app.report(guest("guest-aaaa"), "1.2.3.4")["ok"])      # already in: carries on
        self.app.set_guests_open(True)
        self.assertTrue(self.app.report(guest("guest-bbbb"), "1.2.3.4")["ok"])

    def test_guests_open_is_remembered(self):
        self.app.set_guests_open(False)
        app2 = App(self.path, self.eng, Registry(), self.audio, assets_dir=self.dir, now=lambda: 0)
        self.assertFalse(app2.state()["guests_open"])

    def test_the_show_report_remembers_guests_by_name_after_they_leave(self):
        self.app.set_output("hdmi"); self.app.start_show()
        self.app.report(guest("guest-aaaa", model="Ana", feature=True), "1.2.3.4")
        for _ in range(4):
            self.t[0] += 1; self.app.report(guest("guest-aaaa", model="Ana", feature=True), "1.2.3.4"); self.app.tick()
        self.app.report(guest("guest-bbbb", model="Bo"), "1.2.3.4")
        self.app.guest_leave("guest-aaaa"); self.app.guest_leave("guest-bbbb")               # both closed their pages
        r = self.app.state()["report"]
        self.assertEqual(["Ana", "Bo"], [g["name"] for g in r["guests"]])                    # most airtime first, then the rest
        self.assertGreaterEqual(r["guests"][0]["seconds"], 3); self.assertEqual(0, r["guests"][1]["seconds"])
        self.assertIn("Ana", [x["name"] for x in r["airtime"]])                              # a name, never "guest-aaaa"
        self.assertNotIn("guest-aaaa", [x["name"] for x in r["airtime"]])
        self.app.stop_show(); self.app.start_show(); self.assertEqual([], self.app.state()["report"]["guests"])    # a new show (after a stop) starts a new list

    def test_a_guest_waiting_for_a_turn_is_told_how_many_are_ahead(self):
        self.app.set_output("hdmi"); self.app.start_show()
        ids = ("guest-aaaa", "guest-bbbb", "guest-cccc")
        for g in ids:
            self.app.report(guest(g), "1.2.3.4")
        replies = [self.app.report(guest(g, feature=True), "1.2.3.4") for g in ids]
        self.assertEqual([0, 1, 2], [r["ahead"] for r in replies])
        self.assertIsNone(self.app.report(guest("guest-dddd"), "1.2.3.4")["ahead"])      # not in line
        self.app.report(guest("guest-aaaa", feature=False), "1.2.3.4")                  # the first lets go: everyone moves up
        self.assertEqual([0, 1], [self.app.report(guest(g, feature=True), "1.2.3.4")["ahead"] for g in ids[1:]])

    def test_a_guest_whose_page_went_quiet_is_gone_in_ten_seconds(self):
        self.app.report(guest(), "1.2.3.4")
        self.later(8)
        self.assertIn("guest-ab12", [x["id"] for x in self.app.state()["angles"]])
        self.later(4)
        self.assertNotIn("guest-ab12", [x["id"] for x in self.app.state()["angles"]])

    def test_the_film_code_is_off_by_default_and_a_switch_makes_a_new_one_each_time(self):
        self.assertEqual("", self.app.state()["film_code"]); self.assertTrue(self.app.film_code_ok(None))
        self.app.set_film_code(True); c1 = self.app.state()["film_code"]
        self.assertRegex(c1, r"^[a-z0-9]{6}$")
        self.assertTrue(self.app.film_code_ok(c1)); self.assertFalse(self.app.film_code_ok("nope")); self.assertFalse(self.app.film_code_ok(None))
        self.app.set_film_code(False); self.assertEqual("", self.app.state()["film_code"]); self.assertTrue(self.app.film_code_ok("anything"))
        self.app.set_film_code(True); self.assertNotEqual(c1, self.app.state()["film_code"])

    def test_the_film_code_is_remembered(self):
        self.app.set_film_code(True); c = self.app.state()["film_code"]
        app2 = App(self.path, self.eng, Registry(), self.audio, assets_dir=self.dir, now=lambda: 0)
        self.assertEqual(c, app2.state()["film_code"])

    def test_a_phone_that_is_filming_cannot_also_watch(self):
        self.app.report(guest(), "1.2.3.4"); self.app.note_client("guest-ab12", "192.168.68.77")
        self.assertTrue(self.app.filming_ip("192.168.68.77"))             # the same phone asking for /watch
        self.assertFalse(self.app.filming_ip("192.168.68.78"))            # someone else
        self.assertFalse(self.app.filming_ip("127.0.0.1")); self.assertFalse(self.app.filming_ip(""))
        self.later(8); self.assertTrue(self.app.filming_ip("192.168.68.77"))
        self.later(20)                                                    # the guest is gone: it can watch again
        self.assertFalse(self.app.filming_ip("192.168.68.77"))

    def test_the_video_lan_app_on_a_phone_blocks_watching_there_too(self):
        self.app.report(rep("pixel-8a-3f9c"), "1.2.3.4"); self.app.note_client("pixel-8a-3f9c", "192.168.68.59")
        self.assertTrue(self.app.filming_ip("192.168.68.59"))
        self.t[0] += 30                                                   # app closed: silent past the contact limit
        self.assertFalse(self.app.filming_ip("192.168.68.59"))

    def test_a_guest_who_closes_the_page_goes_at_once_with_their_feature(self):
        self.app.set_output("hdmi"); self.app.start_show()
        self.app.report(guest(feature=True), "1.2.3.4")
        self.assertEqual("guest-ab12", self.eng.last("pick"))
        self.assertTrue(self.app.guest_leave("guest-ab12"))
        self.assertNotIn("guest-ab12", self.eng.defined)
        self.assertNotIn("guest-ab12", [x["id"] for x in self.app.state()["angles"]])

    # --- a guest who has given up (pocket, locked screen, phone put down) is taken off the show ---------------------------------
    def poll(self, **kw):
        return self.app.report(guest(**kw), "1.2.3.4")

    def gone(self):
        return "guest-ab12" not in [a["id"] for a in self.app.state()["angles"]]

    def test_a_hidden_page_is_taken_off_after_twenty_seconds(self):
        self.poll(); self.assertFalse(self.gone())
        for _ in range(4):
            self.t[0] += 4; self.poll(hidden=True)
        self.assertFalse(self.gone())                                  # 12 s hidden: still might be a notification
        self.t[0] += 8; r = self.poll(hidden=True)
        self.assertTrue(self.gone()); self.assertTrue(r["booted"]); self.assertFalse(r["ok"])

    def test_the_boot_reply_says_why_and_a_computers_hidden_page_is_never_taken_off_for_it(self):
        """2026-12-08: a Mac browser tab behind the control room kept being switched off "to save your battery"."""
        self.poll(); self.t[0] += 3
        for _ in range(8):
            self.t[0] += 4; r = self.poll(hidden=True)
        self.assertEqual("hidden", r["why"])
        self.poll(fresh=True)                                            # they tapped Join again
        self.assertFalse(self.gone())
        for _ in range(12):
            self.t[0] += 4; self.assertFalse(self.poll(hidden=True, desktop=True).get("booted"))
        self.assertFalse(self.gone())
        self.t[0] += 3; self.poll(dark=True, desktop=True); self.t[0] += 21
        self.assertEqual("dark", self.poll(dark=True, desktop=True)["why"])     # a dark picture still counts
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui", "film.html")) as fh:
            page = fh.read()
        self.assertIn("desktop: isDesktop", page); self.assertNotIn("to save your battery.\" +", page)

    def test_coming_back_in_time_resets_the_clock(self):
        for _ in range(4):
            self.t[0] += 4; self.poll(hidden=True)
        self.t[0] += 4; self.poll(hidden=False)
        for _ in range(4):
            self.t[0] += 4; self.poll(hidden=True)
        self.assertFalse(self.gone())

    def test_a_dark_picture_is_a_pocket_and_is_taken_off_after_twenty_seconds(self):
        self.poll(); self.t[0] += 3; self.poll(dark=True); self.t[0] += 19; self.assertFalse(self.poll(dark=True).get("booted"))
        self.t[0] += 2; self.assertTrue(self.poll(dark=True)["booted"]); self.assertTrue(self.gone())

    def test_a_phone_that_stays_still_and_is_never_used_is_taken_off_after_five_minutes(self):
        self.poll(moving=False)
        self.t[0] += 290; self.poll(moving=False); self.assertFalse(self.gone())
        self.t[0] += 15; self.assertTrue(self.poll(moving=False)["booted"])

    def test_a_still_phone_that_is_featured_or_on_air_is_not_idle(self):
        self.poll(moving=False)
        self.t[0] += 200; self.poll(moving=False, feature=True)        # asked to be featured: someone is filming on purpose
        self.t[0] += 200; self.poll(moving=False, feature=True); self.assertFalse(self.gone())

    def test_a_phone_that_moves_is_never_idle_and_one_with_no_motion_sensor_is_left_alone(self):
        self.poll(moving=True); self.t[0] += 400; self.poll(moving=True); self.assertFalse(self.gone())
        self.t[0] += 400; self.poll(); self.assertFalse(self.gone())      # no sensor: nothing to judge by

    def test_a_booted_guest_stays_off_until_it_taps_start_again(self):
        self.poll(); self.t[0] += 25; self.poll(dark=True); self.t[0] += 25; self.assertTrue(self.poll(dark=True)["booted"])
        self.t[0] += 5; r = self.poll(); self.assertTrue(r["booted"]); self.assertTrue(self.gone())     # a late poll does not bring it back
        self.t[0] += 5; r = self.poll(fresh=True); self.assertTrue(r["ok"]); self.assertFalse(self.gone())   # Start tapped: a new clip
        self.t[0] += 5; self.assertFalse(self.poll(dark=False).get("booted"))

    def test_the_boot_is_in_the_log_and_leaves_no_message_about_recording(self):
        self.poll(); self.t[0] += 3; self.poll(dark=True); self.t[0] += 25; r = self.poll(dark=True)
        self.assertNotIn("record", " ".join(str(v) for v in r.values()).lower())

    def test_a_booted_guest_on_air_hands_the_show_on(self):
        self.poll(feature=True); self.poll(feature=True)
        self.t[0] += 3; self.poll(feature=True, dark=True); self.t[0] += 25; self.poll(feature=True, dark=True)
        self.assertTrue(self.gone()); self.assertNotEqual("guest-ab12", self.app.engine.status().get("current"))

    def test_leave_cannot_remove_a_real_phone(self):
        self.app.report(rep("pixel-8a-3f9c"), "1.2.3.4")
        self.assertFalse(self.app.guest_leave("pixel-8a-3f9c"))
        self.assertFalse(self.app.guest_leave("guest-nobody"))
        self.assertIn("pixel-8a-3f9c", [x["id"] for x in self.app.state()["angles"]])

    def test_the_tap_still_puts_a_guest_on_air(self):
        self.app.report(guest(), "1.2.3.4")
        self.app.pick("guest-ab12")
        self.assertEqual("guest-ab12", self.eng.last("pick"))



class UsbCameraTests(unittest.TestCase):
    DEV = "/dev/v4l/by-id/usb-HDMI_3.0_USB_Camera_X-video-index0"

    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.t = [1000.0]
        self.eng = FakeEngine(); self.eng.sizes = {}; self.eng.live = []; self.eng.keyframes = {}
        self.app = App(os.path.join(self.dir, "settings.json"), self.eng, Registry(now=lambda: self.t[0]), FakeAudio(),
                       assets_dir=os.path.join(self.dir, "assets"), now=lambda: self.t[0], srt_base=9000)

    def _tick(self, dt=0.3):
        self.t[0] += dt; self.app.tick()

    def test_not_plugged_in_means_nothing_at_all(self):
        self.assertEqual([], self.app.state()["angles"])
        self.assertEqual(["no phones connected yet"], [p for p in self.app.readiness()["problems"] if "phones" in p])

    def test_plugging_it_in_makes_a_first_angle_at_1080p(self):
        self.app.report(rep("p1"), "192.168.8.161")
        self.app.usb_seen(self.DEV)
        self.assertEqual(("usb", None, self.DEV), self.eng.defined["usb"])
        self.assertEqual((1920, 1080), self.eng.sizes["usb"])
        angles = self.app.state()["angles"]
        self.assertEqual(["usb", "p1"], [a["id"] for a in angles])          # first in the tile order
        self.assertEqual("usb", angles[0]["kind"]); self.assertEqual("USB camera", angles[0]["name"])

    def test_it_is_what_goes_on_air_when_streaming_starts(self):
        self.app.report(rep("p1"), "192.168.8.161"); self.app.usb_seen(self.DEV)
        self.eng.live = ["usb"]; self._tick()               # the camera runs (and is in contact) before the show: Logo mode too
        self.app.set_mode("stream")
        self._tick(); self.app.report(rep("p1"), "192.168.8.161"); self._tick()
        self.assertEqual("usb", self.eng.current)

    def test_a_usb_camera_kept_out_of_the_stream_is_record_only_just_like_a_phone(self):
        """2026-11-25 (the owner): a camera that only records, not in the stream, is treated the same whatever it is: off the air, flagged
        record-only on its tile (the same chip as a phone), and a tap on it is refused."""
        self.app.report(rep("p1"), "192.168.8.161"); self.app.usb_seen(self.DEV)
        self.eng.live = ["usb"]; self._tick(); self.app.set_mode("stream")
        self._tick(); self.app.report(rep("p1"), "192.168.8.161"); self._tick()
        self.assertEqual("usb", self.eng.current)
        tile = lambda: [a for a in self.app.state()["angles"] if a["id"] == "usb"][0]
        self.assertFalse(tile()["rec_only"])
        self.app.set_angle("usb", {"enabled": False})
        self.assertTrue(tile()["rec_only"])
        self._tick(); self.app.report(rep("p1"), "192.168.8.161"); self._tick()
        self.assertEqual("p1", self.eng.current)                              # off the air
        with self.assertRaises(ValueError):
            self.app.pick("usb")                                              # same refusal as a kept-out phone
        self.app.set_angle("usb", {"enabled": True})
        self.assertFalse(tile()["rec_only"])

    def test_it_cannot_zoom_and_a_zoom_on_it_does_not_freeze_the_show(self):
        # the owner, 2026-11-22: no USB zoom (the Pi would have to re-encode it). A tap on it must not hold the scene still for nothing.
        self.app.report(rep("p1"), "192.168.8.161"); self.app.usb_seen(self.DEV)
        self.eng.live = ["usb"]; self._tick(); self.app.set_mode("stream")
        self._tick(); self.app.report(rep("p1"), "192.168.8.161"); self._tick()
        self.assertEqual("usb", self.eng.current)
        with self.assertRaises(ValueError):
            self.app.zoom(0.5, 0.5)
        self.assertIsNone(self.app.director.zoomed)

    def test_a_camera_with_no_picture_is_not_put_on_air(self):
        self.app.report(rep("p1"), "192.168.8.161"); self.app.usb_seen(self.DEV)
        self.app.set_mode("stream"); self._tick(); self.app.report(rep("p1"), "192.168.8.161"); self._tick()
        self.assertEqual("p1", self.eng.current)

    def test_4k_only_while_recording_with_the_drive(self):
        # the owner, 2026-11-22: 4K only when it is really recording; the live stream never carries it (4K live throttled the stream).
        self.app.usb_seen(self.DEV)
        self.app.set_mode("stream"); self.assertEqual((1920, 1080), self.eng.sizes["usb"])
        self.eng.rec_why = "no recording drive: the Pi is not recording"
        self.app.set_mode("record"); self.assertEqual((1920, 1080), self.eng.sizes["usb"])      # nowhere to put 4K
        self.app.set_mode("logo"); self.eng.rec_why = ""
        self.app.set_mode("record"); self.assertEqual((3840, 2160), self.eng.sizes["usb"])
        self.app.set_mode("stream"); self.assertEqual((1920, 1080), self.eng.sizes["usb"])
        self.app.set_mode("record"); self.app.set_mode("logo"); self.assertEqual((1920, 1080), self.eng.sizes["usb"])
        self.app.usb_seen(self.DEV); n = self.eng.calls.count(("define", "usb")); self.app.usb_seen(self.DEV)
        self.assertEqual(n, self.eng.calls.count(("define", "usb")))      # the scan every 10 s does not touch it

    def test_plugged_in_during_a_recording_starts_at_4k(self):
        self.app.set_mode("record")
        self.app.usb_seen(self.DEV)
        self.assertEqual((3840, 2160), self.eng.sizes["usb"])

    def test_two_cameras_are_two_angles_and_each_goes_on_its_own(self):
        dev2 = self.DEV.replace("_X-", "_Y-")
        self.app.usb_seen(self.DEV); self.app.usb_seen(dev2); self.app.usb_seen(self.DEV); self.app.usb_seen(dev2)
        angles = self.app.state()["angles"]
        self.assertEqual([("usb", "USB camera"), ("usb2", "USB camera 2")], [(a["id"], a["name"]) for a in angles])
        self.assertEqual(("usb", None, dev2), self.eng.defined["usb2"]); self.assertEqual((1920, 1080), self.eng.sizes["usb2"])
        self.app.set_mode("record"); self.assertEqual((3840, 2160), self.eng.sizes["usb"]); self.assertEqual((3840, 2160), self.eng.sizes["usb2"])
        self.app.usb_gone(self.DEV)
        self.assertEqual(["usb", "usb2"], [a["id"] for a in self.app.state()["angles"]]); self.assertNotIn("usb", self.eng.defined)   # still listed, just not running
        self.assertEqual([True, False], [a["missing"] for a in self.app.state()["angles"]])

    def _on_air_ready(self):
        self.app.report(rep("p1"), "192.168.8.161"); self.app.usb_seen(self.DEV)
        self.eng.live = ["usb"]; self._tick(); self.app.set_mode("stream")
        self._tick(); self.app.report(rep("p1"), "192.168.8.161"); self._tick()

    def test_while_it_records_in_4k_it_is_never_put_live(self):
        self._on_air_ready()
        self.assertEqual("usb", self.eng.current)                          # streaming at 1080p: on air
        self.app.set_mode("record"); self._tick(); self.app.report(rep("p1"), "192.168.8.161"); self._tick()
        self.assertEqual("p1", self.eng.current)                           # recording in 4K: off the live picture
        self.app.pick("usb"); self._tick(); self.app.report(rep("p1"), "192.168.8.161"); self._tick()
        self.assertEqual("p1", self.eng.current)                           # not even a tap
        tile = [a for a in self.app.state()["angles"] if a["id"] == "usb"][0]
        self.assertTrue(tile["rec_only"])
        self.app.set_mode("stream"); self._tick(); self.app.pick("usb"); self._tick()
        self.assertEqual("usb", self.eng.current)                          # back to streaming: live again
        self.assertFalse([a for a in self.app.state()["angles"] if a["id"] == "usb"][0]["rec_only"])

    def test_recording_with_no_drive_keeps_it_live_at_1080p(self):
        self.eng.rec_why = "no recording drive: the Pi is not recording"
        self._on_air_ready()
        self.app.set_mode("record"); self._tick(); self.app.report(rep("p1"), "192.168.8.161"); self.app.pick("usb"); self._tick()
        self.assertEqual("usb", self.eng.current)

    def test_the_macs_own_camera_stays_live_while_recording(self):
        self.app.report(rep("p1"), "192.168.8.161"); self.app.usb_seen("avfoundation:0")
        self.eng.live = ["usb"]; self._tick(); self.app.set_mode("record")
        self._tick(); self.app.report(rep("p1"), "192.168.8.161"); self.app.pick("usb"); self._tick()
        self.assertEqual("usb", self.eng.current)

    def test_unplugged_it_goes_quietly(self):
        self.app.usb_seen(self.DEV); self.app.set_mode("stream")
        self.eng.live = ["usb"]; self._tick()
        self.eng.live = []; self.t[0] += 60
        v = self.app.state()
        self.assertEqual(0, v["alert_count"]); self.assertEqual([], v["angles"][0]["phone"]["alerts"])
        self.app.usb_gone(self.DEV)
        a = self.app.state()["angles"][0]
        self.assertTrue(a["missing"]); self.assertEqual(0, self.app.state()["alert_count"]); self.assertNotIn("usb", self.eng.defined)

    # --- hot-plug (2026-12-12): a camera is known by its serial, so it comes back as the same angle with the same name ---------------
    def test_an_unplugged_camera_stays_listed_as_not_plugged_in(self):
        self.app.usb_seen(self.DEV); self.app.usb_gone(self.DEV)
        a = self.app.state()["angles"][0]
        self.assertEqual("usb", a["id"]); self.assertTrue(a["missing"]); self.assertFalse(a["live"]); self.assertFalse(a["away"])
        self.assertEqual("USB camera: not plugged in", a["missing_text"])
        self.assertNotIn("usb", self.eng.defined)                      # nothing is running for it
        self.app.usb_seen(self.DEV)
        a = self.app.state()["angles"][0]
        self.assertFalse(a["missing"]); self.assertEqual(("usb", None, self.DEV), self.eng.defined["usb"])

    def test_a_replugged_camera_keeps_its_id_name_and_place_even_when_the_other_one_comes_first(self):
        dev2 = self.DEV.replace("_X-", "_Y-")
        self.app.usb_seen(self.DEV); self.app.usb_seen(dev2)
        self.app.set_angle("usb2", {"name": "Drummer"})
        self.app.usb_gone(self.DEV); self.app.usb_gone(dev2)
        self.app.usb_seen(dev2); self.app.usb_seen(self.DEV)           # the other order this time
        names = {a["id"]: a["name"] for a in self.app.state()["angles"]}
        self.assertEqual({"usb": "USB camera", "usb2": "Drummer"}, names)
        self.assertEqual(("usb", None, dev2), self.eng.defined["usb2"]); self.assertEqual(("usb", None, self.DEV), self.eng.defined["usb"])

    def test_cameras_are_remembered_across_an_app_restart(self):
        dev2 = self.DEV.replace("_X-", "_Y-")
        self.app.usb_seen(self.DEV); self.app.usb_seen(dev2)
        self.app.set_angle("usb2", {"name": "Drummer"})
        app2 = App(os.path.join(self.dir, "settings.json"), FakeEngine(), Registry(now=lambda: self.t[0]), FakeAudio(),
                   assets_dir=os.path.join(self.dir, "assets"), now=lambda: self.t[0], srt_base=9000)
        self.assertEqual({"usb": True, "usb2": True}, {a["id"]: a["missing"] for a in app2.state()["angles"]})     # known, not plugged in yet
        app2.usb_seen(dev2)                                             # the fisheye is found first after the reboot
        got = {a["id"]: (a["name"], a["missing"]) for a in app2.state()["angles"]}
        self.assertEqual(("Drummer", False), got["usb2"]); self.assertTrue(got["usb"][1])

    def test_a_camera_that_is_not_plugged_in_is_not_started_again_by_a_size_change(self):
        self.app.usb_seen(self.DEV); self.app.usb_gone(self.DEV)
        self.app.set_mode("record")
        self.assertNotIn("usb", self.eng.defined)

    def test_a_missing_camera_never_counts_as_on_air_or_live_and_a_lost_green_screen_background_turns_off(self):
        self.app.usb_seen(self.DEV)
        self.app.s["greenscreen"] = {"bg": "usb"}
        self.assertFalse(self.app._gs_bg_lost())
        self.app.usb_gone(self.DEV)
        self.assertTrue(self.app._gs_bg_lost())

    # --- wording (2026-12-12): a camera that was streaming and dropped is "reconnecting", only one that never delivered "didn't start" ---
    def _fail(self, aid="usb"):
        from types import SimpleNamespace
        self.app._decision = SimpleNamespace(failed={aid}, target=None, streaming=set(), held=None, logo=False, landed=False, next=None)

    def test_a_camera_that_was_live_and_drops_is_reconnecting_after_5_seconds_and_never_didnt_start(self):
        self.app.usb_seen(self.DEV); self.eng.live = ["usb"]; self._tick()
        self.eng.live = []
        self._tick(3.0); self._fail(); a = self.app.state()["angles"][0]
        self.assertFalse(a["reconnecting"]); self.assertFalse(a["failed"])        # a short dropout shows nothing at all
        self._tick(3.0); self._fail(); a = self.app.state()["angles"][0]
        self.assertTrue(a["reconnecting"]); self.assertFalse(a["failed"])          # it HAD started, so never "didn't start"
        self.eng.live = ["usb"]; self._tick()
        a = self.app.state()["angles"][0]
        self.assertFalse(a["reconnecting"])                                         # frames again: back to normal

    def test_a_camera_that_never_delivered_a_frame_still_says_didnt_start(self):
        self.app.usb_seen(self.DEV); self.eng.live = []
        self._tick(8.0); self._fail(); a = self.app.state()["angles"][0]
        self.assertTrue(a["failed"]); self.assertFalse(a["reconnecting"])

    def test_a_replugged_camera_starts_the_count_again(self):
        self.app.usb_seen(self.DEV); self.eng.live = ["usb"]; self._tick()
        self.eng.live = []; self.app.usb_gone(self.DEV); self.app.usb_seen(self.DEV); self._tick(8.0); self._fail()
        a = self.app.state()["angles"][0]
        self.assertTrue(a["failed"]); self.assertFalse(a["reconnecting"])           # a new pipeline that has not delivered yet

    def test_it_is_not_a_phone(self):
        self.app.usb_seen(self.DEV); self.eng.live = ["usb"]; self._tick()
        self.assertIn("no phones connected yet", self.app.readiness()["problems"])
        self.app.set_mode("record"); self.app.set_mode("logo")
        self.assertEqual([], self.app.registry.take("usb"))                  # no phone commands queued for a camera that never polls
        self.assertNotIn("usb", json.load(open(os.path.join(self.dir, "settings.json")))["angles"])   # and it is not saved: plugging it in is how it comes back

    def test_tile_photo_comes_from_its_own_keyframes(self):
        self.app.usb_seen(self.DEV); self.eng.live = ["usb"]
        self.eng.keyframes["usb"] = b"TS"
        self.app.make_snapshot = lambda ts: b"JPEG" if ts == b"TS" else None
        self.app.usb_snap_sync = True
        self._tick(); self._tick(5)
        self.assertEqual(b"JPEG", self.app.registry.get_snapshot("usb")[0])

    def test_tile_photos_of_a_camera_come_at_most_every_6_seconds(self):
        # 2026-11-24: a photo every 2 s cost a fresh ffmpeg (about half a core) each time and starved the live picture on the Pi
        self.app.usb_seen(self.DEV); self.eng.live = ["usb"]
        self.eng.keyframes["usb"] = b"TS"
        made = []
        self.app.make_snapshot = lambda ts: made.append(1) or b"JPEG"
        self.app.usb_snap_sync = True
        def watched_tick(dt):                                  # an iPad is open: the 1-second tile photo rate applies
            self.t[0] += dt; self.app._viewer_t = self.t[0]; self.app.tick()
        watched_tick(0.3); watched_tick(2); watched_tick(2)
        self.assertEqual(1, len(made))
        watched_tick(3)
        self.assertEqual(2, len(made))

    def test_while_a_show_records_the_tile_photos_come_at_most_every_12_seconds(self):
        # 2026-12-11: a fresh ffmpeg per photo (about 0.9 s on the busy Pi, 2 cameras) took CPU from the recordings; recording comes first
        self.app.usb_seen(self.DEV); self.eng.live = ["usb"]
        self.eng.keyframes["usb"] = b"TS"
        made = []
        self.app.make_snapshot = lambda ts: made.append(1) or b"JPEG"
        self.app.usb_snap_sync = True
        self.app.s["show"] = True
        def watched_tick(dt):
            self.t[0] += dt; self.app._viewer_t = self.t[0]; self.app.tick()
        watched_tick(0.3); watched_tick(6); watched_tick(4)
        self.assertEqual(1, len(made))                         # 10 s after the first: still too soon
        watched_tick(3)
        self.assertEqual(2, len(made))

    def test_the_photo_job_runs_at_the_lowest_priority_on_one_thread(self):
        seen = []
        class R: returncode = 0; stdout = b"\xff\xd8x"
        import vsapp.app as appmod
        orig = appmod.subprocess.run
        appmod.subprocess.run = lambda cmd, **kw: seen.append(cmd) or R()
        try:
            App._ffmpeg_snapshot(b"TS")
        finally:
            appmod.subprocess.run = orig
        cmd = seen[0]
        self.assertEqual(["nice", "-n", "19"], cmd[:3])
        self.assertIn("ffmpeg", cmd)
        self.assertEqual("1", cmd[cmd.index("-threads") + 1])


class OnAirMeansStreamingTests(unittest.TestCase):
    """2026-11-19: a phone picked while the logo is up is not on air: no FEATURED, no red frame, until the show streams."""
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.t = [1000.0]
        self.eng = FakeEngine(); self.audio = FakeAudio()
        self.app = App(os.path.join(self.dir, "settings.json"), self.eng, Registry(now=lambda: self.t[0]), self.audio,
                       assets_dir=os.path.join(self.dir, "assets"), now=lambda: self.t[0], srt_base=9000)
        self.app.set_output("hdmi")
        self.app.report(rep("a"), "1.2.3.4")

    def test_a_picked_phone_is_not_on_air_under_the_logo(self):
        self.app.pick("a")
        self.assertFalse(self.app.report(rep("a"), "1.2.3.4")["on_air"])

    def test_the_same_phone_is_on_air_once_streaming(self):
        self.app.set_mode("stream"); self.app.pick("a")
        self.assertTrue(self.app.report(rep("a"), "1.2.3.4")["on_air"])

    def test_a_guest_is_not_on_air_under_the_logo_and_hears_the_mode(self):
        self.app.report(guest(), "1.2.3.4")
        self.eng.current = "guest-ab12"
        r = self.app.report(guest(), "1.2.3.4")
        self.assertFalse(r["on_air"]); self.assertEqual("logo", r["mode"])
        self.app.set_mode("stream")
        self.assertEqual("stream", self.app.report(guest(), "1.2.3.4")["mode"])

    def test_collecting_is_refused_only_while_recording(self):
        self.app.report(rep("a", files=[{"id": 1, "name": "VS_1.mp4", "size": 9, "t": 1}]), "1.2.3.4")
        self.app.set_mode("stream")
        self.app.collect("a")                                              # Stream mode: the idle phones copy
        self.app.set_mode("record")
        with self.assertRaises(ValueError):
            self.app.collect("a")


class SharedThresholdTests(unittest.TestCase):
    """The video's quiet threshold IS the lights' silence line: setting it here sets it on the lights."""
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.audio = FakeAudio(); self.audio.meter = {"kick": 900, "snare": 300, "floor": 5000, "source": "Mixer", "silent_for": 0.0, "max": 20000}
        self.sent = []
        self.audio.set_floor = lambda v: (self.sent.append(v), float(v))[1]
        self.app = App(os.path.join(self.dir, "s.json"), FakeEngine(), Registry(), self.audio, assets_dir=self.dir)

    def test_the_state_carries_the_lights_meter(self):
        self.assertEqual(900, self.app.state()["audio"]["meter"]["kick"])

    def test_setting_the_threshold_sends_it_to_the_lights(self):
        self.assertEqual(6000.0, self.app.set_threshold(6000))
        self.assertEqual([6000], self.sent)

    def test_a_silly_threshold_is_refused(self):
        for bad in (-1, 0, 40000, "x", None):
            with self.assertRaises(ValueError):
                self.app.set_threshold(bad)
        self.assertEqual([], self.sent)


class VenuePhonesTests(unittest.TestCase):
    """2026-11-19: the rig learns which phones are at the venue each power-up. Last time's phones come back grey ("not here yet")
    with their settings, hide after 2 minutes without a word, and are forgotten after 3 shows in a row without them."""
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.t = [1000.0]
        self.path = os.path.join(self.dir, "settings.json")
        self.boot()
        self.app.report(rep("a", model="Pixel 8a"), "1.2.3.4"); self.app.report(rep("b", model="Pixel 7a"), "1.2.3.4")
        self.app.set_angle("b", {"audio_channels": [3, 4]})

    def boot(self):
        """A power-up: a new App and an empty registry on the same settings file."""
        self.eng = FakeEngine()
        self.app = App(self.path, self.eng, Registry(now=lambda: self.t[0]), FakeAudio(), assets_dir=os.path.join(self.dir, "assets"),
                       now=lambda: self.t[0], srt_base=9000)

    def angle(self, aid):
        return [x for x in self.app.state()["angles"] if x["id"] == aid][0]

    def show(self, *present):
        self.app.start_show()
        for _ in range(3):
            self.t[0] += 1
            for p in present:
                self.app.report(rep(p), "1.2.3.4")
        self.app.stop_show()

    def test_after_a_power_up_last_times_phones_are_grey_not_here_yet_with_their_settings(self):
        self.boot()
        b = self.angle("b")
        self.assertTrue(b["away"]); self.assertFalse(b["hidden"]); self.assertEqual([3, 4], b["audio_channels"])
        self.app.report(rep("b"), "1.2.3.4")
        self.assertFalse(self.angle("b")["away"])

    def test_one_that_has_not_come_two_minutes_after_power_up_is_hidden(self):
        self.boot()
        self.t[0] += 119; self.assertFalse(self.angle("b")["hidden"])
        self.t[0] += 2; self.assertTrue(self.angle("b")["hidden"])

    def test_the_ready_check_does_not_complain_about_phones_not_here_this_time(self):
        self.boot()
        self.app.report(rep("a"), "1.2.3.4")
        self.assertNotIn("Pixel 7a: not connected", self.app.readiness()["problems"])

    def test_a_phone_that_came_this_time_and_dropped_is_still_named(self):
        self.t[0] += 60
        self.assertIn("Pixel 7a: not connected", self.app.readiness()["problems"])

    def test_with_none_here_yet_the_ready_check_says_so_once(self):
        self.boot()
        p = self.app.readiness()["problems"]
        self.assertIn("no phones connected yet", p); self.assertFalse([x for x in p if "not connected" in x and ":" in x])

    def test_three_shows_in_a_row_without_a_phone_forget_it_but_one_visit_resets_the_count(self):
        self.boot(); self.show("a"); self.show("a")
        self.boot(); self.show("a", "b")                  # it came back: the count starts again
        self.boot(); self.show("a"); self.show("a")
        self.assertIn("b", [x["id"] for x in self.app.state()["angles"]])
        self.show("a")
        self.assertNotIn("b", [x["id"] for x in self.app.state()["angles"]])
        self.assertIn("a", [x["id"] for x in self.app.state()["angles"]])

    def test_guests_and_the_usb_camera_are_never_counted(self):
        self.boot()
        for _ in range(4):
            self.show("a", "b")
        self.assertEqual({"a", "b"}, {x["id"] for x in self.app.state()["angles"] if x["kind"] == "phone"})


class TileOrderTests(unittest.TestCase):
    """Drag a tile to reorder: the iPad sends the whole order; unknown ids are refused, ones it left out keep their place after."""
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.app = App(os.path.join(self.dir, "s.json"), FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir)
        for p in ("a", "b", "c"):
            self.app.report(rep(p), "1.2.3.4")

    def order(self):
        return [x["id"] for x in self.app.state()["angles"]]

    def test_the_new_order_sticks(self):
        self.app.set_order(["c", "a", "b"])
        self.assertEqual(["c", "a", "b"], self.order())

    def test_left_out_ones_go_after_and_unknown_ones_are_refused(self):
        self.app.set_order(["b"])
        self.assertEqual("b", self.order()[0])
        with self.assertRaises(ValueError):
            self.app.set_order(["b", "zz"])


class AccessSwitchTests(unittest.TestCase):
    """2026-11-19: two switches. Filming: Closed / Open, and open always means with the code (the QR carries it), everywhere.
    Watching from the internet: Off / Code / Open (the Wi-Fi can always watch)."""
    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.t = [1000.0]
        self.path = os.path.join(self.dir, "s.json")
        self.app = App(self.path, FakeEngine(), Registry(now=lambda: self.t[0]), FakeAudio(), assets_dir=self.dir, now=lambda: self.t[0])

    def test_opening_filming_always_brings_a_code(self):
        self.app.s["film_code"] = ""
        self.app.set_film_access(True)
        self.assertTrue(self.app.state()["guests_open"]); self.assertTrue(self.app.state()["film_code"])
        code = self.app.state()["film_code"]
        self.app.set_film_access(False)
        self.assertFalse(self.app.state()["guests_open"]); self.assertEqual(code, self.app.state()["film_code"])   # kept for next time

    def test_open_without_the_code_is_for_the_wifi_only(self):
        # 2026-11-22 (session 5): "Open, no code" lets anyone on the show's Wi-Fi (or a bridged one) film from a bare link;
        # the internet still needs the code, and the code is kept for it.
        self.app.set_film_access(True, no_code=True)
        st = self.app.state()
        self.assertTrue(st["guests_open"]); self.assertTrue(st["film_no_code"]); self.assertTrue(st["film_code"])
        self.assertTrue(self.app.film_code_ok("", remote=False))
        self.assertTrue(self.app.film_code_ok("wrong", remote=False))
        self.app.set_public(True)
        self.assertFalse(self.app.film_code_ok("", remote=True))
        self.assertTrue(self.app.film_code_ok(st["film_code"], remote=True))
        self.assertEqual("open", self.app.access(remote=False)["film"])
        self.assertEqual("code", self.app.access(remote=True)["film"])
        app2 = App(self.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir)
        self.assertTrue(app2.state()["film_no_code"])                                   # remembered

    def test_open_with_the_code_again_asks_for_it(self):
        self.app.set_film_access(True, no_code=True)
        self.app.set_film_access(True)
        self.assertFalse(self.app.state()["film_no_code"])
        self.assertFalse(self.app.film_code_ok("", remote=False))
        self.app.set_film_access(True, no_code=True); self.app.set_film_access(False)  # closed is closed, whatever the code
        self.assertEqual("off", self.app.access(remote=False)["film"])

    def test_watch_access_is_off_code_or_open_and_remembered(self):
        self.assertEqual("off", self.app.state()["watch_access"])
        self.app.set_watch_access("open")
        app2 = App(self.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir)
        self.assertEqual("open", app2.state()["watch_access"])
        with self.assertRaises(ValueError):
            self.app.set_watch_access("maybe")

    def test_what_the_menu_page_is_told(self):
        self.app.set_film_access(True); self.app.set_watch_access("open")
        self.assertEqual({"watch": "open", "film": "code"}, self.app.access(remote=False))
        self.assertEqual({"watch": "off", "film": "off"}, self.app.access(remote=True))          # the public door is off
        self.app.set_public(True)
        self.assertEqual({"watch": "open", "film": "code"}, self.app.access(remote=True))
        self.app.set_watch_access("off"); self.app.set_film_access(False)
        self.assertEqual({"watch": "open", "film": "off"}, self.app.access(remote=False))          # the Wi-Fi can always watch
        self.assertEqual({"watch": "off", "film": "off"}, self.app.access(remote=True))

    # --- one Internet control (2026-11-22) instead of Public + Watching: off / open (no code) / code / watch_open (film with the code, anyone watches)
    def test_the_internet_control_has_four_steps_and_says_which_one_is_on(self):
        self.assertEqual("off", self.app.state()["internet"])
        for mode, film, watch in (("open", "open", "open"), ("code", "code", "code"), ("watch_open", "code", "open")):
            self.app.set_internet(mode)
            self.assertEqual(mode, self.app.state()["internet"]); self.assertTrue(self.app.public_open())
            self.assertEqual({"watch": watch, "film": film}, self.app.access(remote=True), mode)
        self.app.set_internet("off")
        self.assertEqual(("off", False), (self.app.state()["internet"], self.app.public_open()))
        self.assertEqual({"watch": "off", "film": "off"}, self.app.access(remote=True))
        with self.assertRaises(ValueError):
            self.app.set_internet("film_only")

    def test_no_code_mode_lets_anyone_film_from_the_internet_and_the_wifi(self):
        self.app.set_internet("code")
        self.assertFalse(self.app.film_code_ok("", remote=True)); self.assertFalse(self.app.film_code_ok("", remote=False))
        self.app.set_internet("open")
        self.assertTrue(self.app.film_code_ok("", remote=True)); self.assertTrue(self.app.film_code_ok("", remote=False))
        self.assertTrue(self.app.s["film_code"])                     # a code still exists, for when it is closed again
        self.app.set_internet("off")
        self.assertFalse(self.app.film_code_ok("", remote=True))

    def test_closing_the_internet_drops_internet_guests_and_closed_filming_stays_closed(self):
        self.app.set_internet("open")
        self.app.report({**guest("guest-net1"), "remote": True}, "1.2.3.4")
        self.app.set_internet("off")
        self.assertFalse(self.app.guest_ok("guest-net1"))
        self.app.set_internet("open"); self.app.set_film_access(False)
        self.assertEqual("off", self.app.access(remote=True)["film"])

    def test_the_internet_step_survives_a_restart_and_an_old_film_only_setting_becomes_code(self):
        self.app.set_internet("watch_open")
        again = App(self.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir)
        self.assertEqual("watch_open", again.state()["internet"])
        self.app.set_internet("code"); self.app.s["watch_access"] = "off"; self.app._save()     # a pre-2026-11-22 "film only" door
        again = App(self.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir)
        self.assertEqual(("code", "code"), (again.state()["internet"], again.access(remote=True)["watch"]))

    def test_watchers_are_counted_with_their_names_and_drop_off_when_they_stop(self):
        self.app.watcher_hello("w-aaaa1111", "Ana", remote=False)
        self.app.watcher_hello("w-bbbb2222", "", remote=True)
        w = self.app.state()["watchers"]
        self.assertEqual(2, w["count"]); self.assertEqual({("Ana", False), ("Someone", True)}, {(x["name"], x["remote"]) for x in w["list"]})
        self.t[0] += 10; self.app.watcher_hello("w-aaaa1111", "Ana", remote=False)
        self.t[0] += 8
        self.assertEqual(["Ana"], [x["name"] for x in self.app.state()["watchers"]["list"]])

    def test_a_watcher_id_must_look_like_one_and_there_is_a_ceiling(self):
        with self.assertRaises(ValueError):
            self.app.watcher_hello("../x", "A", remote=False)
        for i in range(300):
            try:
                self.app.watcher_hello("w-%08d" % i, "A", remote=True)
            except ValueError:
                break
        self.assertLessEqual(self.app.state()["watchers"]["count"], 200)


class ShowSoundSettingTests(unittest.TestCase):
    def setUp(self):
        from vsapp.showaudio import Relay
        self.dir = tempfile.mkdtemp()
        self.eng = FakeEngine(); self.eng.show_audio = Relay()
        self.path = os.path.join(self.dir, "s.json")
        self.t = [1000.0]
        self.app = App(self.path, self.eng, Registry(), FakeAudio(), assets_dir=self.dir, now=lambda: self.t[0])

    def test_the_delay_reaches_the_relay_is_remembered_and_shown(self):
        self.app.set_audio_delay(800)
        self.assertEqual(800, self.eng.show_audio.delay_ms)
        self.assertEqual(800, self.app.state()["sound"]["delay_ms"]); self.assertTrue(self.app.state()["sound"]["on"])
        eng2 = FakeEngine(); from vsapp.showaudio import Relay; eng2.show_audio = Relay()
        App(self.path, eng2, Registry(), FakeAudio(), assets_dir=self.dir)
        self.assertEqual(800, eng2.show_audio.delay_ms)

    def test_the_sound_is_not_held_back_unless_someone_sets_it(self):
        """the owner, 2026-11-24: 0 by default and not in the iPad's menus; the mux held the picture 0.6 s to wait for the delayed sound."""
        self.assertEqual(0, self.eng.show_audio.delay_ms)
        self.assertEqual(0, self.app.state()["sound"]["delay_ms"])
        from vsapp.showaudio import Relay
        self.assertEqual(0, Relay().delay_ms)

    def test_a_silly_delay_is_refused(self):
        for bad in (-1, 5000, "x", None, True):
            with self.assertRaises(ValueError):
                self.app.set_audio_delay(bad)

    def quiet(self, secs):
        self.t[0] += 0.25; self.app.audio.silent_for = secs; self.app.tick()

    def test_the_sound_is_muted_in_the_quiet_and_back_with_the_band(self):
        self.quiet(0.0); self.assertFalse(self.eng.show_audio.quiet)
        self.quiet(3.0); self.assertTrue(self.eng.show_audio.quiet)                       # the same moment as the backdrop
        self.quiet(0.0); self.quiet(0.0)
        self.assertFalse(self.eng.show_audio.quiet)

    def test_a_short_pause_in_the_lights_feed_keeps_it_muted_and_a_long_silence_from_them_unmutes(self):
        self.quiet(3.0); self.assertTrue(self.eng.show_audio.quiet)
        self.app.audio.online = False
        for _ in range(8):
            self.quiet(None)                                                                 # 2 s with no word: like the backdrop, hold
        self.assertTrue(self.eng.show_audio.quiet)
        for _ in range(30):
            self.quiet(None)
        self.assertFalse(self.eng.show_audio.quiet)                                         # no word for long: never claim the quiet

    def test_muting_in_the_quiet_can_be_switched_off_and_is_remembered(self):
        self.app.set_quiet_mute(False)
        self.quiet(3.0); self.assertFalse(self.eng.show_audio.quiet)
        self.assertFalse(self.app.state()["sound"]["quiet_mute"])
        eng2 = FakeEngine(); from vsapp.showaudio import Relay; eng2.show_audio = Relay()
        app2 = App(self.path, eng2, Registry(), FakeAudio(), assets_dir=self.dir)
        self.assertFalse(app2.state()["sound"]["quiet_mute"])
        self.app.set_quiet_mute(True); self.quiet(3.0)
        self.assertTrue(self.eng.show_audio.quiet)

    def test_the_state_carries_the_level_going_out(self):
        snd = self.app.state()["sound"]
        self.assertIn("out_db", snd); self.assertIn("muted", snd); self.assertTrue(snd["quiet_mute"])

    def test_without_sound_the_state_says_off(self):
        app = App(os.path.join(self.dir, "t.json"), FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir)
        self.assertFalse(app.state()["sound"]["on"])


class DriveTests(unittest.TestCase):
    """2026-11-21, the owner's method: PI RECORD -> an approved guest drive -> the SD card, never silent; a lent drive is only written after
    the owner says so; a reformat needs the typed phrase, the owner's permission and a drive that is not the system, the Mac or in use."""

    class RecEngine(FakeEngine):
        def __init__(self, recorder):
            super().__init__(); self.recorder = recorder
        def record_start(self, show_id): return self.recorder.start(show_id)
        def record_stop(self): self.recorder.stop()
        def record_status(self): return self.recorder.status()

    def setUp(self):
        from vsapp.drives import DriveManager
        from vsswitch.record import Recorder
        self.dir = tempfile.mkdtemp(); self.t = [1000.0]
        self.sd = os.path.join(self.dir, "sd"); os.makedirs(self.sd)
        self.pi_mnt = os.path.join(self.dir, "pirecord"); os.makedirs(self.pi_mnt)
        self.guest_mnt = os.path.join(self.dir, "guest"); os.makedirs(self.guest_mnt)
        self.rec = Recorder(self.sd, floor_bytes=10 ** 6, mount_ok=lambda p: True, now=lambda: self.t[0], watch_s=0)
        self.addCleanup(self.rec.stop)
        self.eng = self.RecEngine(self.rec)
        self.path = os.path.join(self.dir, "settings.json")
        self.app = App(self.path, self.eng, Registry(now=lambda: self.t[0]), FakeAudio(), assets_dir=self.dir, now=lambda: self.t[0])
        self.ran, self.formatted = [], []
        self.app.enable_drives(DriveManager(sd_root=self.sd, floor_gb=20, now=lambda: self.t[0]), run=self.run_cmd,
                               fmt=self.fake_format, is_mount=lambda p: True)

    def run_cmd(self, args):
        self.ran.append(list(args)); return {"ok": True}

    def fake_format(self, device, uuid, label):
        self.formatted.append((device, uuid, label)); return {"ok": True, "uuid": "NEW-0001", "label": label}

    def d(self, uuid, role, label="", mount=None, ro=False, free=500.0, fstype="exfat"):
        return {"uuid": uuid, "label": label or uuid, "fstype": fstype, "size_gb": 1000.0, "free_gb": free if mount else None, "mountpoint": mount,
                "read_only": ro, "removable": True, "role": role, "device": "/dev/sd" + uuid[:1].lower() + "1", "disk": "/dev/sdx"}

    def pi(self, **kw): return self.d("AAAA", "pi_record", "PI RECORD", self.pi_mnt, **kw)
    def guest(self, role="guest_new", mount=None): return self.d("C0FF", role, "SANDISK", mount)

    def test_pi_record_is_used_and_named_and_the_recorder_writes_there(self):
        self.app.drives_update([self.pi()])
        st = self.app.state()["drives"]
        self.assertEqual(("Recording to PI RECORD", "ok", "AAAA"), (st["banner"], st["level"], st["active"]))
        self.assertEqual(os.path.join(self.pi_mnt, "video_streamer", "guests"), self.rec.root)
        self.assertTrue(os.path.isdir(self.rec.root))

    def test_unplugged_mid_show_it_falls_back_to_the_sd_card_out_loud_and_goes_back_when_it_returns(self):
        self.app.drives_update([self.pi()]); self.app.start_show()
        show = self.rec.show
        self.rec.tap("guest-ab12", b"1" * 188); time.sleep(0.2)
        self.app.drives_update([])                                                     # the scanner has seen it gone twice
        self.assertEqual("PI RECORD missing: recording to the SD card (short shows only)", self.app.state()["drives"]["banner"])
        self.assertIn("SD card", self.app.state()["pi_record"]["drive"])
        self.rec.tap("guest-ab12", b"2" * 188); time.sleep(0.2)
        self.app.drives_update([self.pi()])
        self.assertEqual("Recording to PI RECORD", self.app.state()["drives"]["banner"])
        self.rec.tap("guest-ab12", b"3" * 188); self.app.stop_show()
        pdir = os.path.join(self.pi_mnt, "video_streamer", "guests", show)
        self.assertEqual(b"1" * 188, open(os.path.join(pdir, "guest-ab12.ts"), "rb").read())
        self.assertEqual(b"2" * 188, open(os.path.join(self.sd, show, "guest-ab12-2.ts"), "rb").read())
        self.assertEqual(b"3" * 188, open(os.path.join(pdir, "guest-ab12-3.ts"), "rb").read())
        evs = [json.loads(l) for l in open(self.app.log_path)]
        self.assertEqual(["AAAA", "sd", "AAAA"], [e["active"] for e in evs if e["ev"] == "drive"])

    def test_a_drive_plugged_in_after_a_show_started_with_nowhere_to_record_starts_the_recording(self):
        self.app.drives.sd_root = ""
        self.app.drives_update([]); self.app.start_show()
        self.assertTrue(self.app.state()["pi_record"]["why"]); self.assertIsNone(self.rec.show)
        self.app.drives_update([self.pi()])
        self.assertEqual("", self.app.state()["pi_record"]["why"]); self.assertIsNotNone(self.rec.show)
        self.assertTrue(self.app.state()["pi_record"]["on"])

    class _Desk:
        def __init__(self): self.calls = []
        def start(self, folder): self.calls.append(("start", folder)); return ""
        def stop(self): self.calls.append(("stop",))
        def status(self): return {"running": bool(self.calls and self.calls[-1][0] == "start")}

    def test_a_show_still_on_after_a_restart_gets_its_desk_audio_back_when_the_drive_appears(self):
        """2026-11-30 (the owner): if the Pi restarts mid-show, recording RESUMES; before, only the picture came back, the 32 channels did not."""
        desk = self._Desk(); self.app.multitrack = desk
        self.app.drives.sd_root = ""
        self.app.s["show"] = True; self.app.s["show_started"] = self.app.now() - 30        # what the settings file says after the restart
        self.app.drives_update([self.pi()])
        self.assertIsNotNone(self.rec.show)
        starts = [c for c in desk.calls if c[0] == "start"]
        self.assertEqual(1, len(starts))
        self.assertEqual(os.path.join(self.rec.dir, os.path.basename(self.rec.dir) + " Audio"), starts[0][1])

    def test_a_restart_after_a_long_gap_ends_the_stale_show_and_a_short_gap_keeps_it(self):
        self.app.s["show"] = True; self.app.s["show_started"] = self.app.now() - 7200; self.app.s["alive_at"] = self.app.now() - 3600
        started, seen = self.app.s["show_started"], self.app.s["alive_at"]
        self.app.s.setdefault("sets", {})[setnames.stamp(started)] = {"start": started, "stop": None, "band": "", "where": ""}
        self.assertEqual("ended", self.app.resume_after_restart())                         # an hour of silence: nobody is filming any more
        self.assertFalse(self.app.s["show"])
        self.assertEqual(seen, self.app.s["sets"][setnames.stamp(started)]["stop"])        # its end is when the Pi was last seen, not when we noticed
        self.app.s["show"] = True; self.app.s["show_started"] = self.app.now() - 600; self.app.s["alive_at"] = self.app.now() - 60
        self.assertEqual("resumed", self.app.resume_after_restart())
        self.assertTrue(self.app.s["show"]); self.assertEqual(self.app.s["show_started"], self.app._show_t0)   # so a later Stop records its end
        self.app.s["show"] = False
        self.assertEqual("", self.app.resume_after_restart())                              # no show: nothing to do

    def test_a_show_with_no_heartbeat_at_all_falls_back_to_when_it_started(self):
        self.app.s["show"] = True; self.app.s["show_started"] = self.app.now() - 30; self.app.s.pop("alive_at", None)
        self.assertEqual("resumed", self.app.resume_after_restart())
        self.app.s["show_started"] = self.app.now() - 3 * 3600
        self.assertEqual("ended", self.app.resume_after_restart())

    def test_the_heartbeat_is_written_only_while_a_show_is_on_and_not_every_second(self):
        self.app.beat(); self.assertIsNone(self.app.s.get("alive_at"))
        self.app.s["show"] = True
        self.app.beat(); self.assertEqual(self.t[0], self.app.s["alive_at"])
        written = self.t[0]; self.t[0] += 5; self.app.beat()
        self.assertEqual(written, self.app.s["alive_at"])                                  # settings are rewritten at most every HEARTBEAT_S
        self.t[0] += 40; self.app.beat()
        self.assertEqual(self.t[0], self.app.s["alive_at"])

    def test_an_approved_guest_drive_comes_before_the_sd_card_but_a_new_one_is_never_used(self):
        self.app.drives_update([self.guest(mount=self.guest_mnt)])
        self.assertEqual("sd", self.app.state()["drives"]["active"])
        self.assertTrue([x for x in self.app.state()["drives"]["drives"] if x["uuid"] == "C0FF"][0]["ask"])
        self.app.drives_update([self.guest("guest_approved", self.guest_mnt)])
        self.assertEqual("PI RECORD missing: recording to SANDISK", self.app.state()["drives"]["banner"])

    def test_approving_is_kept_across_a_restart_and_mounts_the_drive(self):
        self.app.drives_update([self.guest()])
        self.app.drive_approve("C0FF")
        self.assertIn(["mount", "C0FF"], self.ran)
        self.assertEqual(["C0FF"], json.load(open(self.path))["drives_approved"])
        again = App(self.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir)
        self.assertEqual(["C0FF"], again.approved_drives())

    def test_approving_a_drive_mounted_read_only_for_a_look_remounts_it_for_writing(self):
        from vsapp.drives import PREVIEW_MOUNT
        self.app.drives_update([self.d("C0FF", "guest_new", "SANDISK", PREVIEW_MOUNT, ro=True)])
        self.app.drive_approve("C0FF")
        self.assertEqual([["umount", "C0FF"], ["mount", "C0FF"]], self.ran)

    def test_only_a_guest_drive_can_be_approved(self):
        self.app.drives_update([self.pi(), self.d("SYS1", "system"), self.d("HFS1", "mac_format", fstype="hfsplus"), self.d("LOCK", "readonly")])
        for u in ("AAAA", "SYS1", "HFS1", "LOCK", "nope"):
            with self.assertRaises(ValueError, msg=u): self.app.drive_approve(u)
        self.assertEqual([], self.app.approved_drives())

    def test_ignore_forgets_an_approval_and_stops_asking(self):
        self.app.drives_update([self.guest()]); self.app.drive_approve("C0FF")
        self.app.drives_update([self.guest("guest_approved", self.guest_mnt)])
        self.app.drive_ignore("C0FF")
        self.assertEqual([], self.app.approved_drives())
        self.app.drives_update([self.guest(mount=self.guest_mnt)])
        row = [x for x in self.app.state()["drives"]["drives"] if x["uuid"] == "C0FF"][0]
        self.assertFalse(row["ask"]); self.assertIn("Ignored", row["reason"])
        self.assertEqual("sd", self.app.state()["drives"]["active"])

    def test_a_pi_record_seen_but_not_mounted_is_mounted_and_said_so_meanwhile(self):
        self.app.drives_update([self.d("AAAA", "pi_record", "PI RECORD", None)])
        self.assertIn(["mount", "AAAA"], self.ran)
        self.assertIn("not mounted", self.app.state()["drives"]["banner"])
        n = len(self.ran); self.app.drives_update([self.d("AAAA", "pi_record", "PI RECORD", None)])
        self.assertEqual(n, len(self.ran))                                            # not every scan: once a minute at most

    def test_the_recorders_alarm_reaches_the_ipad_in_plain_words(self):
        self.app.drives_update([self.pi()]); self.app.start_show()
        self.rec.problem = "the recording drive is read-only"; self.rec.failed = {"guest-ab12": "x"}
        why = self.app.state()["pi_record"]["why"]
        self.assertIn("read-only", why); self.assertIn("carries on", why)

    def test_phone_videos_follow_the_drive_in_use_unless_the_mac_was_chosen(self):
        T = AppTests._Target
        self.app.targets["pirecord"] = T("http://127.0.0.1:9301", "PI RECORD", "pi-record")
        self.app.targets["sd"] = T("http://127.0.0.1:9300", "Pi SD card", "pi-sd")
        self.app.targets["mac"] = T("http://192.168.68.5:9300", "Mac", "mac")
        self.app.drives_update([self.pi()]); self.assertEqual("pirecord", self.app.state()["target"])
        self.app.drives_update([]); self.assertEqual("sd", self.app.state()["target"])
        self.app.use_target("pirecord"); self.assertEqual("sd", self.app.state()["target"])   # a Pi drive means "the Pi chooses"
        self.app.drives_update([self.pi()]); self.assertEqual("pirecord", self.app.state()["target"])
        self.app.use_target("mac"); self.app.drives_update([]); self.assertEqual("mac", self.app.state()["target"])

    # --- reformat -------------------------------------------------------------------------------------------------------------------
    def test_preview_lists_the_top_level_names_and_size_never_what_is_inside(self):
        os.makedirs(os.path.join(self.guest_mnt, "Wedding 2025")); open(os.path.join(self.guest_mnt, "notes.txt"), "w").write("secret words")
        self.app.drives_update([self.guest(mount=self.guest_mnt)])
        p = self.app.drive_preview("C0FF")
        self.assertEqual(["Wedding 2025", "notes.txt"], [i["name"] for i in p["items"]])
        self.assertTrue(p["items"][0]["dir"]); self.assertEqual("ERASE SANDISK", p["confirm"])
        self.assertNotIn("secret", json.dumps(p))

    def test_a_reformat_with_everything_right_formats_and_approves_the_new_drive(self):
        self.app.drives_update([self.guest(mount=self.guest_mnt)])
        phrase = self.app.drive_preview("C0FF")["confirm"]
        r = self.app.drive_format("C0FF", phrase, "SANDISK", True)
        self.assertTrue(r["ok"]); self.assertEqual([("/dev/sdc1", "C0FF", "SANDISK")], self.formatted)
        self.assertIn("NEW-0001", self.app.approved_drives())
        with self.assertRaises(ValueError): self.app.drive_format("C0FF", phrase, "SANDISK", True)   # the phrase is spent

    def test_a_reformat_is_refused_for_every_wrong_case_and_nothing_is_formatted(self):
        self.app.drives_update([self.pi(), self.guest(mount=self.guest_mnt), self.d("SYS1", "system"),
                                self.d("HFS1", "mac_format", "2TB Storage", fstype="hfsplus"), self.d("MMC1", "system", "rootfs"),
                                self.d("LOCK", "readonly", "LOCKED")])
        cases = [("C0FF", "ERASE SANDISK", "SANDISK", False, "permission"),           # no tick
                 ("C0FF", "ERASE SANDIS", "SANDISK", True, "phrase"),                 # typo
                 ("SYS1", None, "X", True, "system"), ("MMC1", None, "X", True, "system"),
                 ("HFS1", None, "X", True, "Mac"), ("AAAA", None, "X", True, "in use"), ("LOCK", None, "X", True, "read-only"),
                 ("C0FF", "ERASE SANDISK", "bad/label!", True, "name")]
        for uuid, typed, label, owner, why in cases:
            if typed is None:
                typed = "ERASE " + (uuid if uuid != "AAAA" else "PI RECORD")
            if uuid == "C0FF":
                self.app.drive_preview("C0FF")
            with self.assertRaises(ValueError, msg=why) as cm:
                self.app.drive_format(uuid, typed, label, owner)
            self.assertIn(why.lower(), str(cm.exception).lower(), uuid)
        self.assertEqual([], self.formatted)

    def test_a_phrase_from_long_ago_or_for_another_drive_does_not_count(self):
        self.app.drives_update([self.guest(mount=self.guest_mnt), self.d("D00D", "guest_new", "OTHER", self.guest_mnt)])
        phrase = self.app.drive_preview("C0FF")["confirm"]
        with self.assertRaises(ValueError): self.app.drive_format("D00D", phrase, "X", True)
        self.t[0] += 600
        with self.assertRaises(ValueError): self.app.drive_format("C0FF", phrase, "X", True)
        self.assertEqual([], self.formatted)

    def test_without_the_drive_manager_nothing_changes(self):
        app = App(os.path.join(self.dir, "plain.json"), FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir)
        self.assertIsNone(app.state()["drives"])
        with self.assertRaises(ValueError): app.drive_approve("C0FF")


def screen(pid="guest-s1", **kw):
    r = {"id": pid, "guest": True, "screen": True, "model": "Ana", "streaming": True}
    r.update(kw); return r


class ScreenShareTests(unittest.TestCase):
    """Session 4 (2026-11-22): a computer shares its screen from /share. Picture only, never recorded, no Feature me, no timeout,
    at most 2 at once; its tile says how it is used: "Backdrop in silence" (the default) or "Show while playing"."""
    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.t = [1000.0]
        self.audio = FakeAudio(); self.eng = FakeEngine(); self.eng.live = []; self.eng.keyframes = {}
        self.app = App(os.path.join(self.dir, "settings.json"), self.eng, Registry(now=lambda: self.t[0]), self.audio,
                       assets_dir=os.path.join(self.dir, "assets"), now=lambda: self.t[0], srt_base=9000)
        self.app.set_output("hdmi"); self.app.start_show()
        self.app.report(rep("a"), "1.2.3.4")

    def later(self, s, r=None):
        for _ in range(int(s * 4)):
            self.t[0] += 0.25
            if r is not None and int(self.t[0] * 4) % 8 == 0:
                self.app.report(r, "1.2.3.4")          # the page keeps polling
            self.app.tick()

    def angle(self, aid="guest-s1"):
        return [x for x in self.app.state()["angles"] if x["id"] == aid][0]

    def test_a_share_is_read_from_mediamtx_as_a_screen_and_its_tile_says_so(self):
        self.assertTrue(self.app.report(screen(), "1.2.3.4")["ok"])
        self.assertEqual(("screen", None, "rtsp://127.0.0.1:8554/guest-s1"), self.eng.defined["guest-s1"])
        a = self.angle()
        self.assertTrue(a["screen"]); self.assertEqual("backdrop", a["screen_role"]); self.assertEqual("Ana", a["name"])

    def test_a_third_share_is_told_screen_share_is_full(self):
        self.assertTrue(self.app.report(screen("guest-s1"), "1.2.3.4")["ok"])
        self.assertTrue(self.app.report(screen("guest-s2"), "1.2.3.4")["ok"])
        r = self.app.report(screen("guest-s3"), "1.2.3.4")
        self.assertEqual((False, True, True), (r["ok"], r["full"], r["screen"]))
        self.assertNotIn("guest-s3", self.eng.defined)

    def test_shares_and_guest_cameras_have_their_own_places(self):
        for i in range(8):
            self.assertTrue(self.app.report(guest(f"guest-w{i}"), "1.2.3.4")["ok"])     # the Wi-Fi cameras are full...
        self.assertTrue(self.app.report(screen(), "1.2.3.4")["ok"])                     # ...a share still gets in
        self.app.guest_leave("guest-w0")
        self.assertTrue(self.app.report(screen("guest-s2"), "1.2.3.4")["ok"])
        self.assertTrue(self.app.report(guest("guest-w9"), "1.2.3.4")["ok"])            # and shares don't take a camera's place

    def test_a_share_is_never_taken_off_for_a_hidden_page_or_sitting_still(self):
        r = screen(hidden=True, moving=False, dark=True)                                 # the sharer went to the YouTube tab
        self.app.report(r, "1.2.3.4")
        self.later(120, r)
        self.assertTrue(self.app.report(r, "1.2.3.4")["ok"])
        self.assertIn("guest-s1", self.eng.defined)

    def test_a_share_gets_no_level_command_and_its_feature_me_does_nothing(self):
        r = self.app.report(screen(feature=True), "1.2.3.4")
        self.assertEqual([], [c for c in r["commands"] if c["cmd"] == "level"])
        self.assertEqual([], self.app.director.featured())

    def test_the_director_hears_each_share_and_its_role(self):
        self.app.report(screen(), "1.2.3.4")
        self.assertEqual({"guest-s1": "backdrop"}, self.app.director.screens)
        self.app.set_angle("guest-s1", {"screen_role": "playing"})
        self.assertEqual("playing", self.angle()["screen_role"])
        self.assertEqual({"guest-s1": "playing"}, self.app.director.screens)
        with self.assertRaises(ValueError):
            self.app.set_angle("guest-s1", {"screen_role": "sometimes"})

    def test_a_playing_share_goes_on_air(self):
        self.app.report(screen(), "1.2.3.4")
        self.app.set_angle("guest-s1", {"screen_role": "playing"})
        self.later(1)
        self.assertEqual("guest-s1", self.eng.current)

    def test_a_zoom_on_a_share_on_air_sends_the_sharer_a_crop(self):
        self.app.report(screen(), "1.2.3.4")
        self.app.set_angle("guest-s1", {"screen_role": "playing"})
        self.later(1, screen())
        self.assertEqual("guest-s1", self.eng.current)
        self.app.report(screen(), "1.2.3.4")                 # (drain what was queued while joining)
        self.app.zoom(0.3, 0.6)
        crops = [c for c in self.app.report(screen(), "1.2.3.4")["commands"] if c["cmd"] == "crop"]
        self.assertEqual([(0.3, 0.6, 2.0)], [(c["x"], c["y"], c["scale"]) for c in crops])

    def test_a_blocked_share_is_not_shown(self):
        self.app.report(screen(), "1.2.3.4")
        self.app.set_angle("guest-s1", {"screen_role": "playing", "enabled": False})
        self.assertEqual({}, self.app.director.screens)
        self.later(1)
        self.assertNotEqual("guest-s1", self.eng.current)

    def test_leaving_takes_the_share_off_the_director(self):
        self.app.report(screen(), "1.2.3.4")
        self.app.guest_leave("guest-s1")
        self.assertEqual({}, self.app.director.screens)

    def test_its_tile_photo_comes_from_its_own_keyframes(self):
        self.app.report(screen(), "1.2.3.4")
        self.eng.live = ["guest-s1"]; self.eng.keyframes["guest-s1"] = b"TS"
        self.app.make_snapshot = lambda ts: b"JPEG" if ts == b"TS" else None
        self.app.usb_snap_sync = True
        self.later(3)
        self.assertEqual(b"JPEG", self.app.registry.get_snapshot("guest-s1")[0])


class FakeTurn:
    def __init__(self, fail=False):
        self.n, self.minted, self.revoked, self.fail = 0, 0, [], fail

    def mint(self, ttl):
        if self.fail:
            raise RuntimeError("down")
        self.n += 1; self.minted += 1
        return {"iceServers": [{"urls": ["turn:t:3478"], "username": f"u{self.n}", "credential": "c"}]}

    def revoke(self, user):
        self.revoked.append(user); return True


class RelayCredentialTests(unittest.TestCase):
    """The steezysound door: each admitted INTERNET guest gets relay (TURN) credentials of their own, thrown away when they leave;
    the month's use is estimated and the door closes itself at the cap."""
    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.t = [1000.0]
        self.app = App(os.path.join(self.dir, "s.json"), FakeEngine(), Registry(now=lambda: self.t[0]), FakeAudio(), assets_dir=self.dir,
                       now=lambda: self.t[0], srt_base=9000)
        self.app.turn = FakeTurn(); self.app.turn_sync = True
        self.app.set_output("hdmi"); self.app.start_show()
        self.app.report(rep("a"), "1.2.3.4")
        self.app.set_internet("code")

    def join(self, pid="guest-ab12", ip="9.9.9.9", remote=True):
        self.app.report(guest(pid, remote=remote), "1.2.3.4"); self.app.note_client(pid, ip)

    def test_an_admitted_internet_guest_gets_credentials_once(self):
        self.join()
        a = self.app.guest_ice("guest-ab12", "9.9.9.9")
        self.assertEqual("u1", a["iceServers"][0]["username"])
        self.assertIs(a, self.app.guest_ice("guest-ab12", "9.9.9.9"))
        self.assertEqual(1, self.app.turn.minted)

    def test_strangers_wifi_guests_and_a_closed_door_get_nothing(self):
        self.assertIsNone(self.app.guest_ice("guest-ab12", "9.9.9.9"))                   # not in the show
        self.join()
        self.assertIsNone(self.app.guest_ice("guest-ab12", "8.8.8.8"))                   # not the address it joined from
        self.join("guest-cd34", "10.0.0.5", remote=False)
        self.assertIsNone(self.app.guest_ice("guest-cd34", "10.0.0.5"))                  # on the Wi-Fi: never needs the relay
        self.assertEqual(0, self.app.turn.minted)
        self.app.set_internet("off")
        self.join("guest-ef56")
        self.assertIsNone(self.app.guest_ice("guest-ef56", "9.9.9.9"))

    def test_no_cloudflare_key_or_a_failing_cloudflare_means_no_credentials_not_a_crash(self):
        self.join(); self.app.turn = FakeTurn(fail=True)
        self.assertIsNone(self.app.guest_ice("guest-ab12", "9.9.9.9"))
        self.app.turn = None
        self.assertIsNone(self.app.guest_ice("guest-ab12", "9.9.9.9"))
        self.assertFalse(self.app.state()["turn"]["on"])

    def test_leaving_kicking_and_closing_the_door_revoke_them(self):
        self.join(); self.app.guest_ice("guest-ab12", "9.9.9.9")
        self.app.guest_leave("guest-ab12")
        self.assertEqual(["u1"], self.app.turn.revoked)
        self.join(); self.app.guest_ice("guest-ab12", "9.9.9.9")
        self.app.set_internet("off")                                                      # drops every internet guest
        self.assertEqual(["u1", "u2"], self.app.turn.revoked)
        self.assertEqual(0, self.app.state()["turn"]["guests"])

    def test_use_is_estimated_per_guest_second_and_the_door_closes_at_the_cap(self):
        self.join(); self.app.guest_ice("guest-ab12", "9.9.9.9")
        self.app.tick(); self.t[0] += 4.0; self.app.tick()
        self.assertAlmostEqual(0.004, self.app.s["turn_gb"], places=4)         # 8 Mbps = 1 MB/s for 4 s
        self.app.s["turn_gb"] = 799.999
        self.t[0] += 4.0; self.app.tick()
        st = self.app.state()
        self.assertTrue(st["turn"]["capped"]); self.assertFalse(st["public_open"])
        self.assertEqual(["u1"], self.app.turn.revoked)
        with self.assertRaises(ValueError):
            self.app.set_internet("code")                                                 # it stays shut until next month
        self.assertFalse(self.app.state()["public_open"])

    def test_a_tunnel_that_drops_forgets_the_guest_and_their_relay(self):
        # the rehearsal's "tunnel drop": the page can no longer report, so after the usual silence the tile goes and the credentials are revoked
        self.join(); self.app.guest_ice("guest-ab12", "9.9.9.9")
        self.t[0] += 11.0; self.app.tick()
        self.assertEqual(["u1"], self.app.turn.revoked); self.assertEqual(0, self.app.state()["turn"]["guests"])
        self.join(); self.assertEqual("u2", self.app.guest_ice("guest-ab12", "9.9.9.9")["iceServers"][0]["username"])    # coming back gets fresh ones

    def test_a_capped_month_changes_nothing_when_opening_is_refused(self):
        self.app.set_internet("off"); self.app.s["turn_month"] = time.strftime("%Y-%m", time.gmtime(self.app.wall())); self.app.s["turn_gb"] = 900.0
        before = (self.app.s.get("film_open"), self.app.s.get("watch_access"))
        with self.assertRaises(ValueError):
            self.app.set_internet("open")
        self.assertEqual(before, (self.app.s.get("film_open"), self.app.s.get("watch_access")))

    def test_a_clock_that_goes_backwards_never_zeroes_the_count(self):
        self.app.s["turn_month"] = "2099-01"; self.app.s["turn_gb"] = 500.0
        self.app.tick()
        self.assertEqual((500.0, "2099-01"), (self.app.s["turn_gb"], self.app.s["turn_month"]))

    def test_credentials_are_remade_near_their_ttl_and_the_old_ones_revoked(self):
        self.join(); self.app.guest_ice("guest-ab12", "9.9.9.9")
        self.t[0] += 5.0; self.app.report(guest(remote=True), "1.2.3.4")
        self.t[0] += 6 * 3600 - 1700
        self.assertEqual("u2", self.app.guest_ice("guest-ab12", "9.9.9.9")["iceServers"][0]["username"])
        self.assertEqual(["u1"], self.app.turn.revoked)

    def test_a_new_month_starts_the_count_again(self):
        self.app.s["turn_gb"] = 900.0; self.app.s["turn_month"] = "2025-01"
        self.app.tick()
        self.assertEqual(0.0, self.app.state()["turn"]["gb"])
        self.app.set_internet("code"); self.assertTrue(self.app.state()["public_open"])


class PlacesTests(unittest.TestCase):
    """2026-11-30 (the owner): the Mac moves files from its own disk to the 2TB later; the Pi asks the 2TB helper and updates its record."""
    SET = "20261124-210637"

    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.app = App(os.path.join(self.dir, "settings.json"), FakeEngine(), Registry(now=lambda: 1000.0), FakeAudio(),
                       assets_dir=os.path.join(self.dir, "assets"), now=lambda: 1000.0, srt_base=9000)
        rec = os.path.join(self.dir, "rec"); os.makedirs(os.path.join(rec, self.SET))
        self.app.engine.recorder = type("R", (), {"root": rec})()
        with open(os.path.join(rec, self.SET, "vs-manifest.json"), "w") as fh:
            json.dump({"show": self.SET, "files": {"Phones__Pixel_7a__a.mp4": "Phones/Pixel 7a/a.mp4"}}, fh)
        self.asked = []
        self.answer = lambda items: [{"have": True, "label": "2TB"} for _ in items]
        self.dry_calls = []
        def have(items, dry=False):
            if dry: self.dry_calls.append(items)
            else: self.asked.append(items)
            return self.answer(items)
        self.link = type("L", (), {"base": "http://x", "key": "k", "ready": lambda s: True, "have": staticmethod(have),
                                   "info": {"archive": True, "label": "2TB"}, "label": "2TB"})()
        self.app.targets["mac"] = self.link
        self.write({"Phones/Pixel 7a/a.mp4": [100, 5.0, True, "Mac disk"], "Front.ts": [7, 6.0, True, "2TB"], "b.ts": [9, 7.0, False, ""]})

    def write(self, files):
        with open(self.app._sent_path(), "w") as fh:
            json.dump({self.SET: files}, fh)

    def test_files_only_on_the_macs_disk_are_asked_about_by_show_sent_name_and_size_and_become_2tb(self):
        self.assertEqual(2, self.app.refresh_places())
        asked = {(x["name"], x["size"]) for x in self.asked[0]}
        self.assertEqual({("Phones__Pixel_7a__a.mp4", 100), ("b.ts", 9)}, asked)                  # Front.ts is already on the 2TB: not asked
        rec = self.app._sent_record()[self.SET]
        self.assertEqual([100, 5.0, True, "2TB"], rec["Phones/Pixel 7a/a.mp4"]); self.assertEqual([9, 7.0, True, "2TB"], rec["b.ts"])

    def phone_file(self):
        """A phone's file that went straight to a Mac's disk on the show's night (the Pi's own ledger of verified copies)."""
        self.app.s["angles"]["pixel-7a-e071"] = {"name": "Pixel 7a", "port": 9001}
        k = "pixel-7a-e071|1000008263|VS_20261124_210638.mp4|169449617"
        self.app.collector._copied[k] = {"dest": "/Users/x/inbox/pixel-7a-e071/VS_20261124_210638.mp4", "kind": "mac", "archive": False}

    def test_a_phones_file_is_asked_about_with_its_show_and_its_cameras_name_so_the_helper_can_find_it_by_sight(self):
        self.phone_file()
        self.app.refresh_places()
        phone = [x for x in self.asked[0] if x["pid"] == "pixel-7a-e071"]
        self.assertEqual([{"pid": "pixel-7a-e071", "name": "VS_20261124_210638.mp4", "size": 169449617, "show": self.SET, "label": "Pixel 7a"}], phone)

    def test_the_preview_asks_with_dry_set_returns_what_would_be_adopted_and_changes_nothing(self):
        self.phone_file()
        self.answer = lambda items: [{"have": False, "label": "", "would_adopt": "/2tb/%s" % x["name"]} for x in items]
        before = dict(self.app.collector._copied); rec = self.app._sent_record()
        out = self.app.places_preview()
        self.assertEqual([], self.asked); self.assertEqual(1, len(self.dry_calls))
        self.assertEqual([{"pid": "pixel-7a-e071", "name": "VS_20261124_210638.mp4", "size": 169449617, "show": self.SET, "label": "Pixel 7a",
                           "would_adopt": "/2tb/VS_20261124_210638.mp4"}], out)
        self.assertEqual(before, self.app.collector._copied); self.assertEqual(rec, self.app._sent_record())

    def test_check_the_2tb_asks_the_helper_now_and_says_how_many_it_confirmed(self):
        self.assertEqual({"ok": True, "changed": 2}, self.app.check_places())
        self.assertEqual(1, len(self.asked))
        self.link.ready = lambda: False
        self.assertEqual({"ok": False, "error": "the 2TB is not connected right now"}, self.app.check_places())

    def test_the_preview_says_why_when_it_cannot_ask(self):
        self.link.ready = lambda: False
        self.assertEqual({"error": "the 2TB helper is not ready"}, self.app.places_preview())

    def test_a_no_changes_nothing_and_an_unreachable_helper_changes_nothing(self):
        before = self.app._sent_record()
        self.answer = lambda items: [{"have": False, "label": ""} for _ in items]
        self.assertEqual(0, self.app.refresh_places()); self.assertEqual(before, self.app._sent_record())
        self.answer = lambda items: []
        self.assertEqual(0, self.app.refresh_places()); self.assertEqual(before, self.app._sent_record())

    def test_only_the_2tb_helper_is_asked_not_the_macs_own_disk_or_no_helper(self):
        self.link.info = {"archive": True, "label": "Mac disk"}
        self.assertEqual(0, self.app.refresh_places()); self.assertEqual([], self.asked)
        self.link.info = {"archive": True, "label": "2TB"}; self.link.ready = lambda: False
        self.assertEqual(0, self.app.refresh_places()); self.assertEqual([], self.asked)
        del self.app.targets["mac"]
        self.assertEqual(0, self.app.refresh_places())

    def test_once_updated_the_file_is_not_work_for_the_archive_again(self):
        folder = os.path.join(self.dir, "rec", self.SET)
        with open(os.path.join(folder, "b.ts"), "wb") as fh: fh.write(b"x" * 9)
        os.utime(os.path.join(folder, "b.ts"), (7.0, 7.0))
        rec = self.app._sent_record()[self.SET]
        self.assertEqual([("b.ts", 9)], [x for x in autosend_mod.pending_files(folder, {}, rec, True) if x[0] == "b.ts"])
        self.app.refresh_places()
        rec = self.app._sent_record()[self.SET]
        self.assertEqual([], [x for x in autosend_mod.pending_files(folder, {}, rec, True) if x[0] == "b.ts"])

    def test_phone_files_that_went_straight_to_the_macs_disk_get_the_check_when_the_2tb_holds_them(self):
        self.write({})
        self.app.collector.verified("pixel-7a", 3, "VS_1.mp4", 500, "a" * 64, dest="/Users/x/Movies/VideoStreamer/.incoming/pixel-7a/VS_1.mp4", kind="mac", archive=False)
        self.app.collector.verified("pixel-8a", 4, "VS_2.mp4", 600, "b" * 64, dest="/Users/x/Movies/VideoStreamer/.incoming/pixel-8a/VS_2.mp4", kind="mac", archive=False)
        self.answer = lambda items: [{"have": x["pid"] == "pixel-7a", "label": "2TB"} for x in items]
        self.assertEqual(1, self.app.refresh_places())
        by = {c["name"]: c["archive"] for c in self.app.collector.copied_items()}
        self.assertEqual({"VS_1.mp4": True, "VS_2.mp4": False}, by)
        self.assertEqual(0, self.app.refresh_places())                             # settled: the 7a is no longer asked, the 8a says no again

    def test_a_nothing_to_ask_makes_no_call(self):
        self.write({"Front.ts": [7, 6.0, True, "2TB"]})
        self.assertEqual(0, self.app.refresh_places()); self.assertEqual([], self.asked)

class SyncRuleTests(unittest.TestCase):
    """2026-11-30 (the owner): copying waits for him. Start syncing allows every set that began before the press; Prioritize allows one set
    and puts it first, and also resumes Pause. Nothing here reads the drive."""
    SET1, SET2 = "20261124-212149", "20261125-212149"

    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.t = [1000.0]
        self.path = os.path.join(self.dir, "settings.json")
        self.app = App(self.path, FakeEngine(), Registry(now=lambda: self.t[0]), FakeAudio(), assets_dir=os.path.join(self.dir, "assets"),
                       now=lambda: self.t[0], srt_base=9000)
        self.app.s["sets"] = {self.SET1: {"start": autosend_mod.show_start(self.SET1)}, self.SET2: {"start": autosend_mod.show_start(self.SET2)}}
        self.f1 = {"id": 1, "name": "VS_20261124_212152.mp4", "size": 5, "t": autosend_mod.show_start(self.SET1) + 3}
        self.f2 = {"id": 2, "name": "VS_20261125_212152.mp4", "size": 5, "t": autosend_mod.show_start(self.SET2) + 3}

    def test_by_default_every_set_waits(self):
        self.assertEqual([0, 0], [self.app._gate("a", self.f1), self.app._gate("a", self.f2)])
        self.assertEqual(0, self.app.collector.waiting("a"))

    def test_start_syncing_allows_sets_that_exist_now_but_not_one_recorded_later(self):
        self.app.sync(all=True)
        self.assertEqual([1, 1], [self.app._gate("a", self.f1), self.app._gate("a", self.f2)])
        later = {"id": 9, "name": "x.mp4", "size": 5, "t": time.time() + 3600}
        self.assertEqual(0, self.app._gate("a", later))

    def test_prioritize_allows_one_set_first_and_leaves_the_other(self):
        self.app.sync(first=self.SET2)
        self.assertEqual([0, 2], [self.app._gate("a", self.f1), self.app._gate("a", self.f2)])

    def test_prioritize_and_start_syncing_both_end_a_pause(self):
        self.app.pause_copy(True); self.app.sync(first=self.SET1)
        self.assertFalse(self.app.collector.paused)
        self.app.pause_copy(True); self.app.sync(all=True)
        self.assertFalse(self.app.collector.paused)

    def test_a_file_from_no_set_is_allowed_by_start_syncing(self):
        stray = {"id": 9, "name": "x.mp4", "size": 5, "t": autosend_mod.show_start(self.SET1) - 5 * 86400}
        self.assertEqual(0, self.app._gate("a", stray))
        self.app.sync(all=True)
        self.assertEqual(1, self.app._gate("a", stray))

    def test_the_choice_survives_a_restart(self):
        self.app.sync(first=self.SET1); self.app.sync(all=True)
        again = App(self.path, FakeEngine(), Registry(now=lambda: self.t[0]), FakeAudio(), assets_dir=os.path.join(self.dir, "assets"),
                    now=lambda: self.t[0], srt_base=9000)
        self.assertEqual("20261124-212149", again.s["sync_first"]); self.assertTrue(again.s["sync_until"])
        self.assertEqual(2, again._gate("a", self.f1))

    def test_a_set_that_does_not_exist_is_refused(self):
        with self.assertRaises(ValueError): self.app.sync(first="nonsense")
        with self.assertRaises(ValueError): self.app.sync(first=["x"])

    def test_pressing_during_a_show_is_remembered_but_nothing_moves(self):
        self.app.s["show"] = True
        self.app.sync(all=True)
        self.assertEqual([], self.app.collector.state_for("a", True))

    def test_the_activity_line_says_what_waits_and_never_the_word_safe(self):
        self.app.mac = type("M", (), {"base": "http://x", "ready": lambda s: True, "info": {"archive": True}})()
        self.app.registry.report({"id": "a", "model": "Pixel", "streaming": False, "files": [self.f1, self.f2]})
        self.app.s["angles"]["a"] = {"name": "Pixel 8a", "order": 0}
        v = self.app._activity_view()
        self.assertEqual("held", v["state"]); self.assertIn("2 sets waiting", v["line"]); self.assertNotIn("safe", v["line"].lower())
        self.app.sync(all=True)
        self.assertNotEqual("held", self.app._activity_view()["state"])

    def test_a_phone_that_joins_low_on_room_with_battery_copies_before_any_show(self):
        self.app.mac = type("M", (), {"base": "http://x", "ready": lambda s: True, "announce": lambda s, *a: True, "info": {}})()
        r = self.app.report({"id": "a", "model": "Pixel", "recording": False, "streaming": False, "battery_pct": 80, "storage_minutes_left": 15,
                             "files": [self.f1]}, "1.2.3.4")
        self.assertEqual([1], [x["id"] for x in r["collect"]])
        r = self.app.report({"id": "b", "model": "Pixel", "recording": False, "streaming": False, "battery_pct": 80, "storage_minutes_left": 400,
                             "files": [self.f2]}, "1.2.3.4")
        self.assertEqual([], r["collect"])

    def test_files_view_says_which_sets_wait_and_what_moves_now(self):
        self.app.mac = type("M", (), {"base": "http://x", "ready": lambda s: True, "announce": lambda s, *a: True, "info": {}})()
        self.app.s["angles"]["a"] = {"name": "Pixel 8a", "order": 0}
        rec = os.path.join(self.dir, "rec")
        for n in (self.SET1, self.SET2):
            os.makedirs(os.path.join(rec, n))
        self.app.engine.recorder = type("R", (), {"root": rec})()
        self.app.registry.report({"id": "a", "model": "Pixel", "streaming": False, "files": [self.f1, self.f2]})
        v = self.app.files_view(fresh=True)
        self.assertEqual([], v["now"])
        self.assertTrue(all(c["state"] == "held" and not c["allowed"] for c in v["shows"]))
        self.app.sync(first=self.SET2)
        self.app.collector.state_for("a", False)                                  # the phone is handed the prioritized file
        self.app.registry.report({"id": "a", "model": "Pixel", "streaming": False, "files": [self.f1, self.f2],
                                  "uploads": [{"id": 2, "name": "VS_20261125_212152.mp4", "sent": 2, "size": 5}]})
        v = self.app.files_view(fresh=True)
        by = {c["id"]: c for c in v["shows"]}
        self.assertEqual(("held", False), (by[self.SET1]["state"], by[self.SET1]["allowed"]))
        self.assertEqual(("copying", True, True), (by[self.SET2]["state"], by[self.SET2]["allowed"], by[self.SET2]["first"]))
        self.assertEqual([("phone", 40)], [(n["from"], n["pct"]) for n in v["now"]])

    def test_a_set_that_is_only_on_the_mac_is_not_held(self):
        from unittest import mock
        self.app.mac = type("M", (), {"base": "http://x", "ready": lambda s: True, "info": {}})()
        rec = os.path.join(self.dir, "rec"); os.makedirs(os.path.join(rec, self.SET1))
        self.app.engine.recorder = type("R", (), {"root": rec})()
        with open(os.path.join(rec, self.SET1, "Front.ts"), "wb") as fh: fh.write(b"x" * 10)
        self.app._sent_record = lambda: {self.SET1: {"Front.ts": [10, os.path.getmtime(os.path.join(rec, self.SET1, "Front.ts")), False, "Mac"]}}
        c = {c["id"]: c for c in self.app.shows_view()}[self.SET1]
        self.assertEqual(("on_mac", "mac"), (c["status"], c["state"]))


class AutoCopyTests(unittest.TestCase):
    """2026-11-30 (the owner): a switch. ON = every set may copy by itself (like Start syncing, pressed for good); OFF = as before."""
    SET1 = "20261124-212149"

    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.path = os.path.join(self.dir, "settings.json")
        self.t = [1000.0]
        self.app = App(self.path, FakeEngine(), Registry(now=lambda: self.t[0]), FakeAudio(), assets_dir=os.path.join(self.dir, "assets"),
                       now=lambda: self.t[0], srt_base=9000)
        self.app.s["sets"] = {self.SET1: {"start": autosend_mod.show_start(self.SET1)}}
        self.f1 = {"id": 1, "name": "VS_20261124_212152.mp4", "size": 5, "t": autosend_mod.show_start(self.SET1) + 3}
        self.later = {"id": 9, "name": "VS_20270101_000000.mp4", "size": 5, "t": time.time() + 3600}

    def test_off_by_default_and_everything_waits(self):
        self.assertFalse(self.app.s["auto_copy"])
        self.assertEqual([0, 0], [self.app._gate("a", self.f1), self.app._show_level(self.SET1)])

    def test_on_lets_every_set_and_every_phone_file_copy_without_a_press(self):
        self.app.set_auto_copy(True)
        self.assertEqual([1, 1, 1], [self.app._gate("a", self.f1), self.app._gate("a", self.later), self.app._show_level(self.SET1)])

    def test_on_still_lets_prioritize_go_first_and_never_copies_a_deleted_set(self):
        self.app.set_auto_copy(True); self.app.sync(first=self.SET1)
        self.assertEqual(2, self.app._gate("a", self.f1))
        self.app._tombstoned = lambda f: True
        self.assertEqual(0, self.app._gate("a", self.f1))

    def test_switching_off_again_goes_back_to_waiting_and_the_choice_survives_a_restart(self):
        self.app.set_auto_copy(True)
        again = App(self.path, FakeEngine(), Registry(now=lambda: self.t[0]), FakeAudio(), assets_dir=os.path.join(self.dir, "assets"),
                    now=lambda: self.t[0], srt_base=9000)
        self.assertTrue(again.s["auto_copy"]); self.assertEqual(1, again._show_level(self.SET1))
        self.app.set_auto_copy(False)
        self.assertEqual(0, self.app._show_level(self.SET1))

    def test_a_stopped_send_stays_held_even_with_auto_copy_on(self):
        self.app.set_auto_copy(True); self.app.s["send_hold"] = [self.SET1]
        self.assertIn(self.SET1, self.app.s["send_hold"])        # auto_send_tick skips held shows before it looks at the level

    def test_only_a_real_boolean_is_accepted(self):
        with self.assertRaises(ValueError): self.app.set_auto_copy("yes")


class TrashRoomTests(unittest.TestCase):
    """2026-11-30 (the owner): when the recording drive is short of room, the trash is emptied early, oldest first (like the phones)."""
    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.t = [1_000_000.0]
        self.app = App(os.path.join(self.dir, "settings.json"), FakeEngine(), Registry(now=lambda: self.t[0]), FakeAudio(),
                       assets_dir=os.path.join(self.dir, "assets"), now=lambda: self.t[0], srt_base=9000)
        self.rec = os.path.join(self.dir, "rec"); os.makedirs(self.rec)
        self.app.engine.recorder = type("R", (), {"root": self.rec})()
        p = os.path.join(self.rec, "20261124-212149", "a.wav"); os.makedirs(os.path.dirname(p))
        with open(p, "wb") as fh: fh.write(b"x" * 100)
        self.app.trash.put([p], "deleted set", show="20261124-212149"); self.t[0] += 7200

    def test_it_empties_the_trash_when_the_drive_is_nearly_full(self):
        self.app._disk_numbers = lambda: (5, 1000)
        self.assertEqual(100, self.app.make_room())
        self.assertEqual([], self.app.trash.entries())

    def test_it_leaves_the_trash_alone_when_there_is_room_or_no_drive(self):
        self.app._disk_numbers = lambda: (900, 1000)
        self.assertEqual(0, self.app.make_room()); self.assertEqual(1, len(self.app.trash.entries()))
        self.app.engine.recorder = type("R", (), {"root": ""})()
        self.assertEqual(0, self.app.make_room())

    def test_a_failing_drive_check_never_raises(self):
        def boom(): raise OSError("gone")
        self.app._disk_numbers = boom
        self.assertEqual(0, self.app.make_room())


class DeskMuxWiringTests(unittest.TestCase):
    """2026-11-30 (the owner): the USB camera's file gets the desk's show mix on the Pi after Stop; nothing is sent as a bare .ts meanwhile."""
    SET = "20261124-212149"

    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.app = App(os.path.join(self.dir, "settings.json"), FakeEngine(), Registry(now=lambda: 1000.0), FakeAudio(),
                       assets_dir=os.path.join(self.dir, "assets"), now=lambda: 1000.0, srt_base=9000)
        self.rec = os.path.join(self.dir, "rec"); os.makedirs(os.path.join(self.rec, self.SET))
        self.app.engine.recorder = type("R", (), {"root": self.rec})()
        self.ran, self.gate = [], threading.Event()
        self.pending = [("x.ts", "x.mp4", "7", "8")]
        real_p, real_proc = deskmux_mod.pending, deskmux_mod.process
        self.mixes = []
        deskmux_mod.pending = lambda d, sent=None, ffprobe="ffprobe", skip=None, mix=(7, 8): list(self.pending)
        def process(d, sent=None, ffmpeg="ffmpeg", ffprobe="ffprobe", log=None, stop=None, skip=None, mix=(7, 8)):
            self.ran.append((os.path.basename(d), sent)); self.mixes.append(tuple(mix)); self.gate.wait(5); return 1
        deskmux_mod.process = process
        self.addCleanup(setattr, deskmux_mod, "pending", real_p); self.addCleanup(setattr, deskmux_mod, "process", real_proc)
        self.gate.set()

    def wait(self):
        for _ in range(100):
            if not self.app._deskmux_busy:
                return
            time.sleep(0.02)

    def camera(self, names=("usb.ts",), audio=".part"):
        """A show folder as it is right after Stop: camera clips named in the recorder's manifest, and the show mix's channel files (`audio`: '' = final, '.part' = still open)."""
        folder = os.path.join(self.rec, self.SET)
        srcs = {}
        for i, n in enumerate(names):
            with open(os.path.join(folder, n), "wb") as fh: fh.write(b"x" * 10)
            srcs[os.path.splitext(n)[0]] = {"file": n, "pieces": [n], "first": (autosend_mod.show_start(self.SET) or 0) + 1.0 + i}
        with open(os.path.join(folder, "manifest.json"), "w") as fh: json.dump({"sources": srcs}, fh)
        adir = os.path.join(folder, self.SET + " Audio"); os.makedirs(adir, exist_ok=True)
        for c in ("07", "08"):
            with open(os.path.join(adir, "Ch%s.wav%s" % (c, audio)), "wb") as fh: fh.write(b"x" * 100)
        return folder

    def test_after_stop_the_show_with_a_sound_less_camera_file_is_processed_once_in_a_thread(self):
        self.assertTrue(self.app.deskmux_tick()); self.wait()
        self.assertEqual([(self.SET, set())], self.ran)

    def test_the_camera_file_gets_the_show_mix_its_set_was_recorded_with(self):
        """2026-12-02: a set's show mix comes from the channel list it was recorded with (here 9+10); older sets keep 7+8."""
        self.app.s.setdefault("sets", {})[self.SET] = {"start": 0, "audio": {"stream": [9, 10], "inputs": [], "names": {}}}
        self.assertTrue(self.app.deskmux_tick()); self.wait()
        self.assertEqual([(9, 10)], self.mixes)

    def test_nothing_is_processed_during_a_show_or_with_no_drive_but_a_running_send_does_not_hold_it_up(self):
        self.app.s["show"] = True; self.assertFalse(self.app.deskmux_tick())
        self.app.s["show"] = False; self.app.engine.recorder = type("R", (), {"root": ""})(); self.assertFalse(self.app.deskmux_tick())
        self.assertEqual([], self.ran)
        self.app.engine.recorder = type("R", (), {"root": self.rec})()
        self.app._send["running"] = True                                          # 2026-12-12: the audio files are going; the cameras' sound is made beside them
        self.assertTrue(self.app.deskmux_tick()); self.wait()
        self.assertEqual(1, len(self.ran))

    def test_a_show_with_nothing_pending_is_left_alone(self):
        self.pending = []
        self.assertFalse(self.app.deskmux_tick()); self.assertEqual([], self.ran)

    def test_files_the_mac_already_has_are_passed_as_sent_so_they_are_never_touched(self):
        with open(self.app._sent_path(), "w") as fh: json.dump({self.SET: {"usb.ts": [1, 1.0, True, "2TB"]}}, fh)
        self.app.deskmux_tick(); self.wait()
        self.assertEqual({"usb.ts"}, self.ran[0][1])

    def test_only_one_run_at_a_time(self):
        self.gate.clear()
        self.assertTrue(self.app.deskmux_tick())
        self.assertFalse(self.app.deskmux_tick())
        self.gate.set(); self.wait()

    def test_the_camera_file_is_held_back_from_a_send_while_it_gets_its_sound_and_the_rest_goes_at_once(self):
        """2026-12-12: the sound of the cameras took 25-40 s and the 28 audio and note files waited for it. Only the camera file waits."""
        self.app.targets["mac"] = type("L", (), {"base": "http://x", "key": "k", "ready": lambda s: True, "info": {}})()
        folder = self.camera(("usb.ts",), audio="")
        with open(os.path.join(folder, "notes.txt"), "wb") as fh: fh.write(b"x" * 10)
        got = {}
        real = sender_mod.send_show
        def fake(show_dir, base, key, secret, **kw):
            got.update(kw); return sender_mod.Result()
        sender_mod.send_show = fake; self.addCleanup(setattr, sender_mod, "send_show", real)
        self.assertTrue(self.app.send_show(self.SET) is not None)
        for _ in range(100):
            if got: break
            time.sleep(0.02)
        self.assertEqual({"usb.ts"}, got["hold"])                                  # only the camera file is held; notes.txt is not

    def test_the_first_minute_after_stop_the_cameras_are_held_even_though_the_show_mix_files_are_still_open_and_the_sound_step_has_not_started(self):
        """2026-12-12 test show: 27 audio files were sent 11 s after Stop, then both camera files went out RAW because the held list was empty
        (pending() lists nothing while the channel files are still being closed) and the sound step never started."""
        self.app.targets["mac"] = type("L", (), {"base": "http://x", "key": "k", "ready": lambda s: True, "info": {}})()
        self.app.s["auto_copy"] = True
        folder = self.camera(("usb.ts", "usb2.ts"), audio=".part")
        for i in range(27):
            with open(os.path.join(folder, "n%02d.wav" % i), "wb") as fh: fh.write(b"x" * 10)
        self.pending = []                                                       # pending() sees nothing yet (the channel files are open)
        self.app._send["running"] = True                                        # a send of the 27 files is running; the sound step is idle
        self.assertEqual({"usb.ts", "usb2.ts"}, self.app._deskmux_held(self.SET, self.rec))
        self.app._send["running"] = False
        sent = []
        real = sender_mod.send_show
        def fake(show_dir, base, key, secret, **kw):
            sent.append(kw.get("hold")); return sender_mod.Result()
        sender_mod.send_show = fake; self.addCleanup(setattr, sender_mod, "send_show", real)
        self.assertTrue(self.app.auto_send_tick())
        for _ in range(100):
            if sent: break
            time.sleep(0.02)
        self.assertEqual([{"usb.ts", "usb2.ts"}], sent)                          # neither camera file leaves in this send, nor in a second one
        self.assertEqual({"usb.ts", "usb2.ts"}, self.app._deskmux_held(self.SET, self.rec))

    def test_a_file_the_sound_step_failed_on_or_found_sound_in_is_let_go_and_so_is_one_with_no_show_mix_or_too_old(self):
        folder = self.camera(("usb.ts",), audio="")
        self.assertEqual({"usb.ts"}, self.app._deskmux_held(self.SET, self.rec))
        self.app._deskmux_skip.add((os.path.join(folder, "usb.ts"), 10))        # failed, or sound of its own: sent as it is
        self.assertEqual(set(), self.app._deskmux_held(self.SET, self.rec))
        self.app._deskmux_skip.clear()
        old = time.time() - self.app.HOLD_CAMERA_S - 5
        os.utime(os.path.join(folder, "usb.ts"), (old, old))                    # never held for ever
        self.assertEqual(set(), self.app._deskmux_held(self.SET, self.rec))
        os.utime(os.path.join(folder, "usb.ts"), None)
        shutil.rmtree(os.path.join(folder, self.SET + " Audio"))                # no show-mix files at all: nothing to add, nothing to wait for
        self.assertEqual(set(), self.app._deskmux_held(self.SET, self.rec))

    def test_the_sound_step_start_and_what_is_held_are_logged(self):
        folder = self.camera(("usb.ts",), audio="")
        lines = []
        self.app.log = lambda ev, **kw: lines.append((ev, kw))
        self.pending = [(os.path.join(folder, "usb.ts"), "usb.mp4", "7", "8")]
        self.assertTrue(self.app.deskmux_tick()); self.wait()
        ev, kw = next(l for l in lines if l[0] == "deskmux_start")
        self.assertEqual(self.SET, kw["show"]); self.assertEqual(["usb.ts"], kw["files"]); self.assertEqual(["usb.ts"], kw["held"])

    def test_the_audio_and_notes_of_a_show_are_sent_at_once_while_its_camera_file_waits_for_sound(self):
        self.app.targets["mac"] = type("L", (), {"base": "http://x", "key": "k", "ready": lambda s: True, "info": {}})()
        self.app.s["auto_copy"] = True
        folder = self.camera(("usb.ts",), audio="")
        with open(os.path.join(folder, "Ch11.wav"), "wb") as fh: fh.write(b"x" * 10)
        started = []
        self.app.send_show = lambda *a, **k: started.append(a) or {}
        self.assertTrue(self.app.auto_send_tick()); self.assertEqual(1, len(started))


class UsbSlowLinkTests(unittest.TestCase):
    """2026-12-20: a USB 2 dongle recorded 4K at 15 fps / 14 Mbit/s; its 1080p30 is the better picture."""
    def test_a_camera_on_a_usb2_link_records_1080p_and_stays_on_air_while_a_usb3_one_records_4k(self):
        from vsapp import webcam
        d = tempfile.mkdtemp()
        app = App(os.path.join(d, "s.json"), FakeEngine(), Registry(), FakeAudio(), assets_dir=d)
        app._usb_size = lambda: webcam.UHD                                  # a show is recording
        speeds = {"/dev/slow": 480, "/dev/fast": 5000}
        orig = webcam.usb_speed_mbit
        webcam.usb_speed_mbit = lambda dev, *a, **k: speeds.get(dev)
        self.addCleanup(setattr, webcam, "usb_speed_mbit", orig)
        self.assertEqual(webcam.HD, app._usb_size_for("/dev/slow"))
        self.assertEqual(webcam.UHD, app._usb_size_for("/dev/fast"))
        self.assertEqual(webcam.UHD, app._usb_size_for("/dev/unknown"))       # cannot tell: as before
        self.assertFalse(app._rec_only({"usb": True, "device": "/dev/slow"}))
        self.assertTrue(app._rec_only({"usb": True, "device": "/dev/fast"}))

    def test_the_speed_comes_from_the_usb_devices_own_speed_file(self):
        from vsapp import webcam
        r = tempfile.mkdtemp()
        usb = os.path.join(r, "devices", "1-1.2.2"); node = os.path.join(usb, "1-1.2.2:1.0", "video4linux", "video0")
        os.makedirs(node); os.makedirs(os.path.join(r, "class"))
        with open(os.path.join(usb, "speed"), "w") as fh: fh.write("480\n")
        os.symlink(node, os.path.join(r, "class", "video0"))
        byid = os.path.join(r, "by-id-cam"); os.symlink("/dev/video0", byid)      # like /dev/v4l/by-id/...: a link to the video0 node
        self.assertEqual(480, webcam.usb_speed_mbit(byid, sys_root=os.path.join(r, "class")))
        self.assertIsNone(webcam.usb_speed_mbit("/nonexistent/video9", sys_root=os.path.join(r, "class")))
