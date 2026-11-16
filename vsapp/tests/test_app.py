import json
import os
import tempfile
import unittest

from vsapp.app import App
from vsapp.registry import Registry


class FakeEngine:
    def __init__(self):
        self.calls = []; self.defined = {}; self.output = "neither"
    def define(self, name, kind, port=None, path=None): self.defined[name] = (kind, port, path); self.calls.append(("define", name))
    def undefine(self, name): self.defined.pop(name, None); self.calls.append(("undefine", name))
    def set_output(self, m): self.output = m; self.calls.append(("output", m))
    def set_control(self, m): self.calls.append(("control", m))
    def pick(self, n): self.calls.append(("pick", n))
    def set_override(self, n): self.calls.append(("override", n))
    def set_fallback(self, n): self.calls.append(("fallback", n))
    def status(self): return {"current": None, "live": [], "output": self.output}
    def last(self, kind): return [c for c in self.calls if c[0] == kind][-1][1]


class FakeAudio:
    def __init__(self): self.v = ([0.1] * 4, False); online = True
    def get(self): return self.v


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

    def test_new_phone_gets_an_angle_a_port_and_stream_target(self):
        reply = self.app.report(rep("a"), server_ip="192.168.8.161")
        self.assertEqual(reply["stream_to"], "192.168.8.161:9000")
        reply2 = self.app.report(rep("b"), server_ip="192.168.8.161")
        self.assertEqual(reply2["stream_to"], "192.168.8.161:9001")
        self.assertEqual(self.app.report(rep("a"), "192.168.8.161")["stream_to"], "192.168.8.161:9000")   # stable
        self.assertEqual(self.eng.defined["a"], ("phone", 9000, None))

    def test_angle_defaults_to_the_phone_model_name_and_can_be_renamed(self):
        self.app.report(rep("a"), "1.2.3.4")
        self.assertEqual(self.app.state()["angles"][0]["name"], "Pixel 8a")
        self.app.set_angle("a", {"name": "Horns"})
        self.assertEqual(self.app.state()["angles"][0]["name"], "Horns")

    def test_settings_persist_across_restart(self):
        self.app.report(rep("a"), "1.2.3.4"); self.app.set_angle("a", {"name": "Horns", "audio_channels": [2, 3]})
        self.app.set_output("hdmi")
        app2 = App(self.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir, now=lambda: 0)
        a = app2.state()["angles"][0]
        self.assertEqual((a["name"], a["audio_channels"], app2.state()["output"]), ("Horns", [2, 3], "hdmi"))
        self.assertEqual(app2.engine.defined["a"][1], 9000)

    def test_stream_wanted_only_in_record_stream_mode_and_when_output_is_not_neither(self):
        self.assertFalse(self.app.report(rep("a"), "1.2.3.4")["stream"])            # output starts as neither
        self.app.set_output("hdmi")
        self.assertFalse(self.app.report(rep("a"), "1.2.3.4")["stream"])            # show not started yet
        self.app.start_show()
        self.assertTrue(self.app.report(rep("a"), "1.2.3.4")["stream"])
        self.app.set_angle("a", {"phone_mode": "record"})
        self.assertFalse(self.app.report(rep("a"), "1.2.3.4")["stream"])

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
        return [c["cmd"] for c in self.app.report(rep("a", **kw), "1.2.3.4")["commands"]]

    def test_before_the_show_nothing_is_started_and_no_recording_nag(self):
        self.assertEqual(self.cmds(recording=False, streaming=False), [])
        self.assertEqual(self.app.state()["angles"][0]["phone"]["alerts"], [])

    def test_starting_the_show_starts_every_phone_and_a_late_phone_right_away(self):
        self.app.report(rep("a", recording=False), "1.2.3.4")
        self.app.start_show()
        self.assertEqual(self.cmds(recording=False), ["rec_start"])
        self.t[0] += 11
        self.assertEqual([c["cmd"] for c in self.app.report(rep("late", recording=False), "1.2.3.4")["commands"]], ["rec_start"])

    def test_show_does_not_spam_start_and_skips_recording_phones_and_idle_ones(self):
        self.app.start_show()
        self.assertEqual(self.cmds(recording=True), [])
        self.assertEqual(self.cmds(recording=False), ["rec_start"])
        self.assertEqual(self.cmds(recording=False), [])                      # throttled
        self.app.set_angle("a", {"phone_mode": "idle"}); self.t[0] += 30
        self.assertEqual(self.cmds(recording=False), [])

    def test_stopping_the_show_stops_all_phones_once(self):
        self.app.report(rep("a"), "1.2.3.4"); self.app.report(rep("b"), "1.2.3.4")
        self.app.start_show(); self.app.stop_show()
        self.assertFalse(self.app.state()["show"])
        self.assertEqual(self.cmds(), ["rec_stop"])
        self.assertEqual(self.cmds(), [])
        self.assertEqual(self.cmds(recording=False), [])                      # and it does not restart

    def test_show_state_survives_a_restart(self):
        self.app.start_show()
        app2 = App(self.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir, now=lambda: 0)
        self.assertTrue(app2.state()["show"])

    def test_unknown_command_is_rejected(self):
        with self.assertRaises(ValueError):
            self.app.command("a", {"cmd": "format_phone"})

    def test_tapping_an_angle_switches_to_manual_and_picks_it(self):
        self.app.report(rep("a"), "1.2.3.4")
        self.app.pick("a")
        self.assertEqual(self.app.state()["control"], "manual")
        self.assertEqual(self.eng.last("pick"), "a")

    def test_control_modes_map_to_the_engine(self):
        self.app.set_control("hold"); self.assertEqual(self.eng.last("control"), "hold")
        self.app.set_control("auto"); self.assertEqual(self.eng.last("control"), "auto")
        self.app.set_control("smart"); self.assertEqual(self.eng.last("control"), "manual")
        with self.assertRaises(ValueError):
            self.app.set_control("nonsense")

    def test_output_modes_are_validated(self):
        with self.assertRaises(ValueError):
            self.app.set_output("projector")

    def _logo(self, band="Band A"):
        d = os.path.join(self.dir, "assets", band, "logos"); os.makedirs(d, exist_ok=True)
        p = os.path.join(d, "logo.ts"); open(p, "wb").write(b"x"); return p

    def test_silence_shows_the_band_logo_and_sound_brings_the_angles_back(self):
        self._logo(); self.app.reload_assets(); self.app.set_band("Band A")
        self.assertEqual(self.eng.defined["logo"][0], "clip")
        self.audio.v = ([0.0] * 4, True)
        for _ in range(7):
            self.t[0] += 1; self.app.tick()
        self.assertEqual(self.eng.last("override"), "logo")
        self.audio.v = ([0.5] * 4, False)
        for _ in range(3):
            self.t[0] += 1; self.app.tick()
        self.assertIsNone(self.eng.last("override"))

    def test_silence_without_a_logo_changes_nothing(self):
        self.audio.v = ([0.0] * 4, True)
        for _ in range(8):
            self.t[0] += 1; self.app.tick()
        self.assertFalse([c for c in self.eng.calls if c == ("override", "logo")])

    def test_smart_control_picks_the_angle_with_the_loud_channel(self):
        for pid in ("a", "b"):
            self.app.report(rep(pid), "1.2.3.4")
        self.app.set_angle("a", {"audio_channels": [0]}); self.app.set_angle("b", {"audio_channels": [1]})
        self.app.set_control("smart")
        self.audio.v = ([0.05, 0.9, 0, 0], False)
        for _ in range(5):
            self.t[0] += 1; self.app.tick()
        self.assertEqual(self.eng.last("pick"), "b")
        self.audio.v = ([0.9, 0.05, 0, 0], False)
        for _ in range(6):
            self.t[0] += 1; self.app.tick()
        self.assertEqual(self.eng.last("pick"), "a")

    def test_disabled_angle_is_removed_from_the_engine_and_stops_streaming(self):
        self.app.set_output("hdmi"); self.app.start_show(); self.app.report(rep("a"), "1.2.3.4")
        self.app.set_angle("a", {"enabled": False})
        self.assertNotIn("a", self.eng.defined)
        self.assertFalse(self.app.report(rep("a"), "1.2.3.4")["stream"])

    def test_state_has_phone_diagnostics_and_alerts(self):
        self.app.report(rep("a", battery_pct=5, tilt_deg=40), "1.2.3.4")
        a = self.app.state()["angles"][0]
        self.assertEqual({x["kind"] for x in a["phone"]["alerts"]}, {"battery", "tipped"})
        self.assertEqual(self.app.state()["alert_count"], 2)

    def test_phone_that_never_reported_has_no_phone_block(self):
        self.app.set_angle("x", {"name": "Ghost"})
        self.assertIsNone(self.app.state()["angles"][0]["phone"])

    def test_bad_settings_file_falls_back_to_defaults(self):
        open(self.path, "w").write("{not json")
        app = App(self.path, FakeEngine(), Registry(), FakeAudio(), assets_dir=self.dir, now=lambda: 0)
        self.assertEqual(app.state()["angles"], [])


if __name__ == "__main__":
    unittest.main()
