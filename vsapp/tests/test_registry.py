import unittest

from vsapp.registry import Registry, alerts_for, needs_for


def report(**kw):
    r = {"id": "p1", "model": "Pixel 8a", "battery_pct": 80, "charging": False, "minutes_left": 300, "temp_c": 34.0,
         "thermal": 0, "free_gb": 40.0, "storage_minutes_left": 300, "wifi_rssi": -55, "wifi_mbps": 400,
         "recording": True, "streaming": True, "stream_ok": True, "tilt_deg": 2}
    r.update(kw)
    return r


def kinds(al):
    return {a["kind"]: a["level"] for a in al}


class AlertTests(unittest.TestCase):
    def test_healthy_phone_has_no_alerts(self):
        self.assertEqual(alerts_for(report(), age=1, want_stream=True), [])

    def test_battery_warns_within_60_minutes_and_is_red_under_20(self):
        # the owner, 2026-11-22: warn under 60 min, red under 20 (was 30 / 10)
        self.assertEqual(alerts_for(report(battery_pct=30, minutes_left=75), 1, True), [])
        self.assertEqual(kinds(alerts_for(report(battery_pct=25, minutes_left=45), 1, True)), {"battery": "warn"})
        self.assertEqual(kinds(alerts_for(report(battery_pct=12, minutes_left=15), 1, True)), {"battery": "bad"})
        self.assertEqual(alerts_for(report(battery_pct=8, minutes_left=8, charging=True), 1, True), [])

    def test_battery_without_an_estimate_falls_back_to_the_percentage(self):
        self.assertEqual(kinds(alerts_for(report(battery_pct=18, minutes_left=None), 1, True)), {"battery": "warn"})
        self.assertEqual(kinds(alerts_for(report(battery_pct=8, minutes_left=None), 1, True)), {"battery": "bad"})
        self.assertEqual(alerts_for(report(battery_pct=40, minutes_left=None), 1, True), [])

    def test_battery_is_one_line_with_percent_and_time(self):
        al = alerts_for(report(battery_pct=16, minutes_left=23), 1, True)
        self.assertEqual(1, len(al))
        self.assertEqual("battery 16% · ~23 min left", al[0]["text"])

    def test_heat(self):
        self.assertEqual(kinds(alerts_for(report(thermal=2), 1, True)), {"heat": "warn"})
        self.assertEqual(kinds(alerts_for(report(thermal=3), 1, True)), {"heat": "bad"})
        self.assertEqual(kinds(alerts_for(report(temp_c=41), 1, True)), {"heat": "warn"})

    def test_storage_warns_within_60_minutes_and_is_red_under_20(self):
        self.assertEqual(alerts_for(report(free_gb=8, storage_minutes_left=75), 1, True), [])
        self.assertEqual(kinds(alerts_for(report(free_gb=10, storage_minutes_left=15), 1, True)), {"storage": "bad"})
        self.assertEqual(kinds(alerts_for(report(free_gb=30, storage_minutes_left=45), 1, True)), {"storage": "warn"})
        self.assertEqual(kinds(alerts_for(report(free_gb=1, storage_minutes_left=None), 1, True)), {"storage": "bad"})
        self.assertEqual("storage full in ~8 min (10 GB)", alerts_for(report(free_gb=10.4, storage_minutes_left=8), 1, True)[0]["text"])

    def test_wifi(self):
        self.assertEqual(kinds(alerts_for(report(wifi_rssi=-80), 1, True)), {"wifi": "warn"})

    def test_a_guest_whose_phone_is_off_level_is_told_not_being_held_not_tipped_over(self):
        al = alerts_for(report(guest=True, tilt_deg=50), 1, True)
        self.assertEqual({"tipped": "warn"}, kinds(al))                               # kind kept so the iPad needs no change
        self.assertIn("held", al[0]["text"]); self.assertNotIn("tipped", al[0]["text"])
        self.assertEqual([], alerts_for(report(guest=True, tilt_deg=3), 1, True))     # a phone steady on a tripod is not nagged
        self.assertIn("tipped over", alerts_for(report(tilt_deg=50), 1, True)[0]["text"])   # crew phones keep the old words

    def test_tipped_over(self):
        self.assertEqual(kinds(alerts_for(report(tilt_deg=30), 1, True)), {"tipped": "bad"})
        self.assertEqual(kinds(alerts_for(report(tilt_deg=-30), 1, True)), {"tipped": "bad"})

    def test_not_recording_and_stream_down(self):
        self.assertEqual(kinds(alerts_for(report(recording=False), 1, True)), {"recording": "warn"})
        self.assertEqual(kinds(alerts_for(report(streaming=False), 1, True)), {"stream": "warn"})
        self.assertEqual(kinds(alerts_for(report(stream_ok=False), 1, True)), {"stream": "warn"})
        self.assertEqual(alerts_for(report(streaming=False, stream_ok=False), 1, False), [])  # not wanted: fine

    def test_heat_says_what_the_phone_is_doing_about_it(self):
        sev = alerts_for(report(thermal=3), 1, True)[0]; crit = alerts_for(report(thermal=4), 1, True)[0]
        self.assertEqual("bad", sev["level"]); self.assertIn("stream paused", sev["text"]); self.assertIn("still recording", sev["text"])
        self.assertEqual("bad", crit["level"]); self.assertIn("recording stops", crit["text"])
        hot_charging = alerts_for(report(thermal=2, temp_c=43.0, charging=True), 1, True)[0]
        self.assertIn("charger", hot_charging["text"])                     # a wireless pad makes a recording phone hotter
        self.assertNotIn("charger", alerts_for(report(thermal=2, temp_c=43.0, charging=False), 1, True)[0]["text"])

    def test_a_phone_we_cannot_hear_has_one_alert_and_no_stale_ones(self):
        stale = report(battery_pct=8, minutes_left=10, tilt_deg=80, thermal=3, wifi_rssi=-90, free_gb=0.5, recording=False)
        al = alerts_for(stale, 20, True)
        self.assertEqual(kinds(al), {"contact": "warn"})                  # no battery / tipped / heat / wifi: all of it is old news
        self.assertIn("not connected", al[0]["text"])
        self.assertEqual(kinds(alerts_for(stale, 90, True)), {"contact": "bad"})

    def test_charging_but_still_draining_is_worth_a_warning(self):
        al = alerts_for(report(battery_pct=40, charging=True, charge_rate=-6.0, minutes_left=None), 1, True)
        self.assertEqual(kinds(al), {"battery": "warn"}); self.assertIn("charging", al[0]["text"])
        al = alerts_for(report(battery_pct=9, charging=True, charge_rate=-6.0, minutes_left=None), 1, True)
        self.assertEqual(kinds(al), {"battery": "bad"})
        self.assertEqual(alerts_for(report(battery_pct=40, charging=True, charge_rate=20.0), 1, True), [])   # filling: fine
        self.assertEqual(alerts_for(report(battery_pct=40, charging=True), 1, True), [])                      # no rate yet: fine
        self.assertEqual(alerts_for(report(battery_pct=100, charging=True, charge_rate=0.0), 1, True), [])    # full

    def test_view_gives_minutes_to_full_while_charging(self):
        t = [100.0]; reg = Registry(now=lambda: t[0])
        reg.report(report(battery_pct=60, charging=True, charge_rate=30.0))
        self.assertEqual(reg.view("p1", False)["minutes_to_full"], 80)                 # 40 % at 30 %/h
        reg.report(report(battery_pct=60, charging=True, charge_rate=-3.0))
        self.assertIsNone(reg.view("p1", False)["minutes_to_full"])
        reg.report(report(battery_pct=60, charging=False, charge_rate=30.0))
        self.assertIsNone(reg.view("p1", False)["minutes_to_full"])
        reg.report(report(battery_pct=100, charging=True, charge_rate=0.0))
        self.assertEqual(reg.view("p1", False)["minutes_to_full"], 0)

    def test_view_marks_a_silent_phone_offline(self):
        t = [100.0]; reg = Registry(now=lambda: t[0])
        reg.report(report()); self.assertFalse(reg.view("p1", False)["offline"])
        t[0] += 20; v = reg.view("p1", False)
        self.assertTrue(v["offline"]); self.assertEqual(v["alerts"][0]["kind"], "contact")

    def test_no_contact(self):
        self.assertEqual(kinds(alerts_for(report(), 20, True)), {"contact": "warn"})
        self.assertEqual(kinds(alerts_for(report(), 60, True)), {"contact": "bad"})

    def test_idle_mode_does_not_nag_about_recording(self):
        self.assertEqual(alerts_for(report(recording=False), 1, True, phone_mode="idle"), [])

    def test_not_recording_says_why_in_one_line(self):
        al = alerts_for(report(recording=False, error="battery low", battery_pct=6, minutes_left=None), 1, True)
        self.assertEqual({"battery": "bad", "recording": "bad"}, kinds(al))
        self.assertEqual("not recording: battery low", [a for a in al if a["kind"] == "recording"][0]["text"])

    def test_error_that_repeats_another_alert_is_dropped(self):
        self.assertEqual({"battery": "bad"}, kinds(alerts_for(report(error="battery low", battery_pct=6, minutes_left=None), 1, True)))

    def test_error_text_is_an_alert(self):
        self.assertEqual(kinds(alerts_for(report(error="camera busy"), 1, True)), {"error": "warn"})


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.t = [1000.0]
        self.reg = Registry(now=lambda: self.t[0])

    def test_new_phone_registers_itself_with_model_name(self):
        self.reg.report(report(id="a1", model="Pixel 7a"))
        self.assertEqual(self.reg.ids(), ["a1"])
        self.assertEqual(self.reg.view("a1", True)["model"], "Pixel 7a")

    def test_age_grows_without_reports(self):
        self.reg.report(report())
        self.t[0] += 12
        self.assertAlmostEqual(self.reg.view("p1", True)["age"], 12, places=1)

    def test_commands_are_delivered_once_in_order(self):
        self.reg.report(report())
        self.reg.queue("p1", {"cmd": "snapshot"}); self.reg.queue("p1", {"cmd": "zoom", "value": 2.0})
        self.assertEqual([c["cmd"] for c in self.reg.report(report())], ["snapshot", "zoom"])
        self.assertEqual(self.reg.report(report()), [])

    def test_commands_for_unknown_phone_are_kept_until_it_appears(self):
        self.reg.queue("late", {"cmd": "snapshot"})
        self.assertEqual(len(self.reg.report(report(id="late"))), 1)

    def test_command_queue_is_bounded(self):
        for i in range(100):
            self.reg.queue("p1", {"cmd": "snapshot"})
        self.assertLessEqual(len(self.reg.report(report())), 20)

    def test_snapshot_is_stored_with_time(self):
        self.reg.report(report())
        self.reg.set_snapshot("p1", b"\xff\xd8jpeg")
        data, ts = self.reg.get_snapshot("p1")
        self.assertEqual((data, ts), (b"\xff\xd8jpeg", 1000.0))
        self.assertEqual(self.reg.get_snapshot("zzz"), (None, None))

    def test_snapshot_age_in_view(self):
        self.reg.report(report()); self.reg.set_snapshot("p1", b"x")
        self.t[0] += 30
        self.assertAlmostEqual(self.reg.view("p1", True)["snapshot_age"], 30, places=1)
        self.assertIsNone(Registry(now=lambda: 0).view("nope", True))

    def test_view_includes_alerts(self):
        self.reg.report(report(battery_pct=5, minutes_left=20))
        self.assertEqual([a["kind"] for a in self.reg.view("p1", True)["alerts"]], ["battery"])


    def test_take_returns_and_clears_queued_commands_without_a_report(self):
        self.reg.report(report())
        self.reg.queue("p1", {"cmd": "snapshot"})
        self.assertEqual(self.reg.take("p1"), [{"cmd": "snapshot"}])
        self.assertEqual(self.reg.take("p1"), [])

    def test_age_is_seconds_since_the_last_report_or_none(self):
        self.assertIsNone(self.reg.age("p1"))
        self.reg.report(report())
        self.t[0] += 7
        self.assertEqual(self.reg.age("p1"), 7)


if __name__ == "__main__":
    unittest.main()


class FilesInReportsTests(unittest.TestCase):
    """Storage step 2: a phone lists its 4K files and what it is uploading; hostile values never get through."""
    def setUp(self):
        self.reg = Registry(now=lambda: 1000.0)

    def f(self, **kw):
        d = {"id": 41, "name": "VS_20261117_101500.mp4", "size": 7_000_000_000, "t": 1763374500, "sha": "a" * 64}
        d.update(kw); return d

    def test_files_and_uploads_are_kept_and_typed(self):
        self.reg.report(report(files=[self.f(), self.f(id=42, pending=True, sha=None)],
                               uploads=[{"id": 41, "name": "VS_x.mp4", "sent": 10, "size": 100, "state": "sending"}]))
        files = self.reg.files_of("p1")
        self.assertEqual([41, 42], [x["id"] for x in files])
        self.assertEqual("a" * 64, files[0]["sha"]); self.assertTrue(files[1]["pending"]); self.assertNotIn("sha", files[1])
        v = self.reg.view("p1", True)
        self.assertNotIn("files", v)                                    # /state stays small
        self.assertEqual((2, 14.0), (v["files_n"], round(v["files_gb"], 1)))
        self.assertEqual("sending", v["uploads"][0]["state"])

    def test_junk_is_dropped_and_lists_are_capped(self):
        bad = [self.f(id="x"), self.f(name=None), self.f(size=-1), self.f(sha="zz"), "str", None, self.f(id=True), self.f(size=float("nan"))]
        self.reg.report(report(files=bad + [self.f(id=i) for i in range(1000, 1400)], uploads="no"))
        files = self.reg.files_of("p1")
        self.assertEqual(200, len(files))
        self.assertTrue(all(isinstance(x["id"], int) and x["size"] >= 0 and isinstance(x["name"], str) for x in files))
        self.assertNotIn("zz", [x.get("sha") for x in files])
        self.assertEqual([], self.reg.view("p1", True)["uploads"])
        self.reg.report(report(files="nope")); self.assertEqual([], self.reg.files_of("p1"))

    def test_streaming_only_mode_never_complains_about_not_recording(self):
        r = report(recording=False)
        self.assertIn("recording", kinds(alerts_for(r, 1, True, "record_stream")))
        self.assertNotIn("recording", kinds(alerts_for(r, 1, True, "stream")))

    def test_names_are_plain_file_names_only(self):
        self.reg.report(report(files=[self.f(name="../../etc/passwd"), self.f(id=2, name="a" * 500 + ".mp4"), self.f(id=3, name="ok.mp4")]))
        names = [x["name"] for x in self.reg.files_of("p1")]
        self.assertEqual(["passwd", "a" * 96, "ok.mp4"], names)

    def test_guests_never_get_a_file_list(self):
        self.reg.report(report(id="guest-ab12", guest=True, files=[self.f()]))
        self.assertEqual([], self.reg.files_of("guest-ab12"))

    def test_a_report_without_the_list_keeps_the_last_one(self):
        self.reg.report(report(files=[self.f()]))
        self.reg.report(report())
        self.assertEqual(1, len(self.reg.files_of("p1")))
        self.reg.report(report(files=[]))
        self.assertEqual(0, len(self.reg.files_of("p1")))


class NeedsTests(unittest.TestCase):
    """What needs the operator's decision or a hand: a copy prompt for a phone short on storage, a plug-in reminder for a low battery."""

    def test_a_phone_with_plenty_of_everything_needs_nothing(self):
        self.assertEqual([], needs_for(report(battery_pct=80, charging=False, free_gb=50.0, storage_minutes_left=200), 1.0, "the Pi's drive", 3))

    def test_low_storage_with_files_to_copy_and_a_destination_asks_to_copy(self):
        n = needs_for(report(free_gb=1.0), 1.0, "PI RECORD", 4)
        self.assertEqual(["storage"], [x["kind"] for x in n])
        self.assertEqual("collect", n[0]["action"])
        self.assertIn("PI RECORD", n[0]["text"]); self.assertIn("4", n[0]["text"])

    def test_low_storage_by_minutes_left_asks_too(self):
        self.assertEqual("collect", needs_for(report(storage_minutes_left=12), 1.0, "PI RECORD", 1)[0]["action"])

    def test_low_storage_without_a_destination_says_so_and_offers_no_button(self):
        n = needs_for(report(free_gb=1.0), 1.0, None, 4)
        self.assertIsNone(n[0]["action"]); self.assertIn("no destination", n[0]["text"])

    def test_low_storage_with_nothing_to_copy_just_says_free_space(self):
        n = needs_for(report(free_gb=1.0), 1.0, "PI RECORD", 0)
        self.assertIsNone(n[0]["action"]); self.assertIn("free", n[0]["text"])

    def test_a_low_battery_that_is_not_charging_asks_to_plug_it_in(self):
        n = needs_for(report(battery_pct=22, charging=False), 1.0, None, 0)
        self.assertEqual(["charge"], [x["kind"] for x in n]); self.assertIn("plug", n[0]["text"].lower()); self.assertEqual("warn", n[0]["level"])
        self.assertEqual("bad", needs_for(report(battery_pct=8, charging=False), 1.0, None, 0)[0]["level"])

    def test_a_charging_phone_is_not_reminded(self):
        self.assertEqual([], needs_for(report(battery_pct=22, charging=True), 1.0, None, 0))

    def test_a_phone_we_cannot_hear_needs_nothing_here(self):
        self.assertEqual([], needs_for(report(battery_pct=5, charging=False, free_gb=0.1), 99.0, "PI RECORD", 4))


class PhoneLatencyFieldTests(unittest.TestCase):
    def test_the_phones_own_frame_delay_is_kept(self):
        """APK 0.31 (2026-11-30): how long the phone holds each frame (camera to encoder, and to the network) and whether its encoder
        took the low-latency settings. The photo test put ~0.4 s of the moto's 1.27 s inside the phone."""
        from vsapp.registry import clean_report
        r = clean_report(report(enc_ms=180, send_ms=215, enc_mode="low-latency"))
        self.assertEqual(180, r["enc_ms"]); self.assertEqual(215, r["send_ms"]); self.assertEqual("low-latency", r["enc_mode"])
        self.assertIsNone(clean_report(report(enc_ms="lots"))["enc_ms"])                    # a wrong type is unknown, not an error
