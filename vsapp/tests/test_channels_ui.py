"""The Channels screen (group 3 step 4, 2026-12-02): the shared block in both apps' pages, driven in headless Chromium.

The same JavaScript block (ChannelsUI) lives in vsapp/ui/index.html and stage_lighting/ui/index.html; the first test checks
they are identical. The rest load just that block into an empty page with a fake server holding the map (rev checks and
all) and tap through it. Skipped where Playwright's Chromium is not installed."""
import json
import os
import re
import unittest

from vsapp import audio_map as am

HERE = os.path.dirname(os.path.abspath(__file__))
VIDEO_PAGE = os.path.join(HERE, "..", "ui", "index.html")
LIGHTS_PAGE = os.path.join(HERE, "..", "..", "..", "stage_lighting", "ui", "index.html")
BLOCK = re.compile(r"// ==== channels-ui:.*?// ==== end channels-ui ====\n", re.S)


def block(path):
    with open(path, encoding="utf-8") as f:
        m = BLOCK.search(f.read())
    return m.group(0) if m else None


class SameBlock(unittest.TestCase):
    def test_both_apps_have_the_same_channels_screen(self):
        mine = block(VIDEO_PAGE)
        self.assertIsNotNone(mine)
        if not os.path.exists(LIGHTS_PAGE):
            self.skipTest("no stage_lighting checkout beside this one")
        self.assertEqual(mine, block(LIGHTS_PAGE), "copy the channels-ui block between the two index.html files")


class PageWords(unittest.TestCase):
    """Test feedback 2026-12-02: a big gear by "Sound in" opens the Sound sheet; its section is called Inputs; no "desk" in the
    words people read (the owner: say audio interface, mixer, 2-channel or recording mixer)."""
    def test_the_gear_opens_the_sound_sheet_and_the_section_is_inputs(self):
        html = open(VIDEO_PAGE, encoding="utf-8").read()
        self.assertIn('id="sndgear"', html)
        self.assertIn('$("#sndgear").onclick = () => openSound();', html)
        self.assertIn('id="inputs">Inputs</label>', html)
        self.assertNotIn("DESK_NAMES", html)

    def test_the_sound_sheet_never_says_desk(self):
        html = open(VIDEO_PAGE, encoding="utf-8").read()
        start = html.index("function openSound(){")
        sheet = html[start:html.index("ChannelsUI.mount", start)]
        self.assertNotIn("desk", sheet.lower())


HARNESS = """<!DOCTYPE html><html><head><meta charset="utf-8"></head><body><div id="ch"></div><script>
%(block)s
window.SRV = {map: %(map)s, devices: %(devices)s, saves: [], bumpBeforeSave: false, streamOk: true, confirmOk: true};
window.confirm = () => SRV.confirmOk;
const io = {
  load: async () => ({map: JSON.parse(JSON.stringify(SRV.map)), problems: [], devices: SRV.devices && JSON.parse(JSON.stringify(SRV.devices))}),
  save: async (map, rev) => {
    if (SRV.bumpBeforeSave) { SRV.bumpBeforeSave = false; SRV.map.rev += 1; }
    if (rev !== SRV.map.rev) return {status: 409, body: {map: SRV.map, error: "changed"}};
    SRV.saves.push(JSON.parse(JSON.stringify(map)));
    SRV.map = JSON.parse(JSON.stringify(map)); SRV.map.rev = rev + 1;
    return {status: 200, body: {map: JSON.parse(JSON.stringify(SRV.map))}};
  },
  confirmStream: () => SRV.streamOk,
};
window.UI = ChannelsUI.mount(document.getElementById("ch"), io);
</script></body></html>"""

DEVICES = {"listed": True, "preferred": "", "cards": [
    {"name": "Ui24", "channels": 32, "preferred": False, "in_use": True},
    {"name": "Scarlett 2i2 USB", "channels": 2, "preferred": False, "in_use": False}]}


def studio(rev=3):
    """A saved channel list in the layout these screens were first written against (show mix on 7+8, kick/snare on 9+10, drums tagged, instrument names):
    the factory default is now the mixer's main mix, 1+2 (2026-12-06), so the tests that need the old layout say so."""
    m = dict(am.defaults(), rev=rev)
    m["roles"] = {"stream": [7, 8], "beat": [9, 10]}
    m["groups"] = dict(m["groups"], drums=[20, 25, 26, 27, 28, 29, 30])
    m["names"] = dict(m["names"], **{"11": "Guit1", "20": "Tom F", "25": "Kick", "26": "Snare"})
    return m


class Screen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest("no playwright here")
        try:
            cls._pw = sync_playwright().start()
            cls.browser = cls._pw.chromium.launch()
        except Exception as e:
            raise unittest.SkipTest("no headless Chromium here: %s" % e)
        cls.block = block(VIDEO_PAGE)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()

    def open(self, devices=DEVICES, m=None):
        m = m or dict(am.defaults(), rev=3)
        page = self.browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        self.addCleanup(page.close)
        page.set_content(HARNESS % {"block": self.block, "map": json.dumps(m), "devices": json.dumps(devices)})
        page.wait_for_selector("#ch .chgrp")
        return page

    def srv(self, page):
        return page.evaluate("SRV")

    def tap(self, page, sel):
        page.click("#ch " + sel)

    def test_three_closed_groups_with_their_counts_and_the_roles(self):
        p = self.open(m=studio())
        self.assertEqual(p.locator("#ch .chgrp span").all_inner_texts(), ["▸ Mixes (10)", "▸ Instruments (22)"])
        self.assertIn("Kick and Snare: beat detection · Drum: video angle choices", p.inner_text("#ch"))
        self.assertIn("Stream 7+8 · Kick/snare 9+10", p.inner_text("#ch .chroles"))
        self.assertEqual(p.locator("#ch .chrow").count(), 0)
        self.tap(p, "[data-grp=inputs]")
        self.assertEqual(p.locator("#ch .chrow").count(), 22)
        self.assertIn("Guit1", p.inner_text("#ch [data-ch='11']"))

    def test_the_computer_output_card_is_offered_in_the_card_picker_with_its_own_label(self):
        dev = {"listed": True, "preferred": "", "cards": DEVICES["cards"] + [
            {"name": "Computer output", "channels": 2, "kind": "computer", "label": "Computer output (what this Mac plays)", "ok": True, "preferred": False, "in_use": False}]}
        p = self.open(devices=dev)
        self.assertIn("Computer output (what this Mac plays)", p.locator("#ch select option").all_inner_texts())

    def test_a_mixer_with_no_saved_list_shows_the_main_mix_as_the_stream(self):
        p = self.open()                                                  # the factory default
        self.assertIn("Stream 1+2 · Kick/snare 1+2", p.inner_text("#ch .chroles"))

    def test_a_tap_shows_the_buttons_and_move_comes_first(self):
        p = self.open()
        self.tap(p, "[data-grp=inputs]")
        self.tap(p, "[data-ch='12']")
        self.assertEqual(p.locator("#ch .chacts button").first.inner_text(), "Move to Mixes")
        self.assertEqual(self.srv(p)["saves"], [])                       # a tap alone never changes anything

    def test_moving_an_input_to_the_mixes(self):
        p = self.open(m=studio())
        self.tap(p, "[data-grp=inputs]")
        self.assertIn("DRUM", p.inner_text("#ch [data-ch='25']"))          # drums are a tag on the instrument now
        self.tap(p, ".chlist [data-ch='25'][data-group=inputs]")
        self.tap(p, "[data-act=move]")
        p.wait_for_function("SRV.saves.length === 1")
        m = self.srv(p)["map"]
        self.assertIn(25, m["groups"]["mixes"])
        self.assertNotIn(25, m["groups"]["inputs"])
        self.assertNotIn(25, m["groups"]["drums"])                       # a mix cannot be a drum
        self.assertEqual(am.validate(m)[1], [])
        self.assertIn("25 moved to Mixes", p.inner_text("#ch .chmsg"))

    def test_the_stream_cannot_be_moved_away(self):
        p = self.open(m=studio())
        self.tap(p, "[data-grp=mixes]")
        self.tap(p, "[data-ch='7']")
        self.tap(p, "[data-act=move]")
        self.assertIn("carries the stream", p.inner_text("#ch .chmsg"))
        self.assertEqual(self.srv(p)["saves"], [])

    def test_stream_asks_first_and_sets_one_side(self):
        p = self.open(m=studio())
        p.evaluate("SRV.streamOk = false")
        self.tap(p, "[data-grp=mixes]")
        self.tap(p, "[data-ch='9']")
        self.tap(p, "[data-act=streamR]")
        self.assertEqual(self.srv(p)["saves"], [])
        p.evaluate("SRV.streamOk = true")
        self.tap(p, "[data-act=streamR]")
        p.wait_for_function("SRV.saves.length === 1")
        self.assertEqual(self.srv(p)["map"]["roles"]["stream"], [7, 9])

    def test_kick_and_snare(self):
        p = self.open()
        self.tap(p, "[data-grp=inputs]")
        self.tap(p, "[data-ch='25']")
        self.tap(p, "[data-act=kick]")
        p.wait_for_function("SRV.saves.length === 1")
        self.tap(p, "[data-ch='26']")
        self.tap(p, "[data-act=snare]")
        p.wait_for_function("SRV.saves.length === 2")
        self.assertEqual(self.srv(p)["map"]["roles"]["beat"], [25, 26])
        self.assertIn("KICK", p.inner_text("#ch [data-ch='25']"))

    def test_drum_on_and_off(self):
        p = self.open()
        self.tap(p, "[data-grp=inputs]")
        self.tap(p, "[data-ch='11']")
        self.tap(p, "[data-act=drum]")
        p.wait_for_function("SRV.saves.length === 1")
        self.assertIn(11, self.srv(p)["map"]["groups"]["drums"])
        self.tap(p, "[data-act=drum]")
        p.wait_for_function("SRV.saves.length === 2")
        self.assertNotIn(11, self.srv(p)["map"]["groups"]["drums"])

    def test_rename_and_clear_a_name(self):
        p = self.open()
        self.tap(p, "[data-grp=inputs]")
        self.tap(p, "[data-ch='11']")
        self.tap(p, "[data-act=rename]")
        p.fill("#ch [data-name]", "Lead <b>")
        self.tap(p, "[data-act=name-save]")
        p.wait_for_function("SRV.saves.length === 1")
        self.assertEqual(self.srv(p)["map"]["names"]["11"], "Lead <b>")
        self.assertIn("Lead <b>", p.inner_text("#ch [data-ch='11']"))     # shown as text, never as markup
        self.tap(p, "[data-act=rename]")
        p.fill("#ch [data-name]", "  ")
        p.press("#ch [data-name]", "Enter")
        p.wait_for_function("SRV.saves.length === 2")
        self.assertNotIn("11", self.srv(p)["map"]["names"])

    def test_changed_in_the_other_app_reloads_and_says_so(self):
        p = self.open()
        p.evaluate("SRV.bumpBeforeSave = true")
        self.tap(p, "[data-grp=inputs]")
        self.tap(p, "[data-ch='11']")
        self.tap(p, "[data-act=drum]")
        p.wait_for_function("document.querySelector('#ch .chmsg').innerText.includes('other app')")
        self.assertEqual(self.srv(p)["saves"], [])
        self.tap(p, "[data-act=drum]")                                    # after the reload a second try lands
        p.wait_for_function("SRV.saves.length === 1")

    def test_picking_a_card_asks_and_saves_the_pick(self):
        p = self.open()
        p.evaluate("SRV.confirmOk = false")
        p.select_option("#ch [data-card]", "1")
        self.assertEqual(self.srv(p)["saves"], [])
        p.evaluate("SRV.confirmOk = true")
        p.select_option("#ch [data-card]", "1")
        p.wait_for_function("SRV.saves.length === 1")
        self.assertEqual(self.srv(p)["saves"][0]["device"], "Scarlett 2i2 USB")

    def test_swap_left_right_on_a_two_channel_input(self):
        m = dict(am.defaults(), rev=1, device="USB Aux", in_use="USB Aux", channels=2, names={},
                 groups={"mixes": [1, 2], "inputs": [], "drums": []}, roles={"stream": [1, 2], "beat": [1, 2]})
        aux = {"listed": True, "preferred": "USB Aux", "cards": [
            DEVICES["cards"][0], {"name": "USB Aux", "channels": 2, "dongles": 2, "label": "USB Aux (2 dongles, stereo)",
                                  "preferred": True, "in_use": True}]}
        p = self.open(devices=aux, m=m)
        self.assertIn("USB Aux (2 dongles, stereo)", p.inner_text("#ch [data-card]"))
        p.evaluate("SRV.streamOk = false")
        self.tap(p, "[data-act=swap]")
        self.assertEqual(self.srv(p)["saves"], [])                       # it changes what viewers hear: asks first
        p.evaluate("SRV.streamOk = true")
        self.tap(p, "[data-act=swap]")
        p.wait_for_function("SRV.saves.length === 1")
        self.assertEqual(self.srv(p)["map"]["roles"], {"stream": [2, 1], "beat": [2, 1]})

    def test_a_two_channel_input_says_what_it_feeds(self):
        m = dict(am.defaults(), rev=1, device="USB Aux", in_use="USB Aux", channels=2, names={},
                 groups={"mixes": [1, 2], "inputs": [], "drums": []}, roles={"stream": [2, 1], "beat": [2, 1]})
        p = self.open(devices={"listed": True, "preferred": "USB Aux", "cards": [
            {"name": "USB Aux", "channels": 2, "label": "USB Aux (2 dongles, stereo)", "preferred": True, "in_use": True}]}, m=m)
        self.assertIn("Using a 2-channel input (USB Aux (2 dongles, stereo)): it feeds the stream and beat detection "
                      "(kick right, snare left).", p.inner_text("#ch"))

    def test_an_unknown_interface_says_it_was_guessed(self):
        m = dict(am.defaults(), rev=1, device="Mystery 16", in_use="Mystery 16", channels=16, names={},
                 groups={"mixes": [1, 2], "inputs": list(range(3, 17)), "drums": []}, roles={"stream": [1, 2], "beat": [1, 2]})
        p = self.open(devices={"listed": True, "preferred": "Mystery 16", "cards": [
            {"name": "Mystery 16", "channels": 16, "guessed": True, "preferred": True, "in_use": True}]}, m=m)
        self.assertIn("Unknown interface: 1+2 guessed as the mix. Tap a channel to fix.", p.inner_text("#ch"))

    def test_the_description_and_no_hint_on_the_mixer(self):
        p = self.open()
        t = p.inner_text("#ch")
        self.assertIn("Configure audio interface monitor mix and/or input channels to be used for beat detection and auto-dim, "
                      "mic light, and video too. Tap a channel to change how its treated", t)
        self.assertNotIn("Using a", t)
        self.assertNotIn("desk", t.lower())

    def test_no_swap_on_the_mixer(self):
        p = self.open()
        self.assertEqual(p.locator("#ch [data-act=swap]").count(), 0)

    def test_a_picked_card_that_is_away_is_said(self):
        m = dict(am.defaults(), rev=1, device="Scarlett 2i2 USB")
        p = self.open(devices={"listed": True, "preferred": "Scarlett 2i2 USB", "cards": [DEVICES["cards"][0]]}, m=m)
        self.assertIn("Picked Scarlett 2i2 USB, not plugged in", p.inner_text("#ch"))

    def test_without_the_lights_the_card_is_only_shown(self):
        p = self.open(devices=None)
        self.assertEqual(p.locator("#ch [data-card]").count(), 0)
        self.assertIn("picked in the lights app", p.inner_text("#ch"))


class ControlRoom(unittest.TestCase):
    """The real page and the real server (a temporary folder, no lights): Sound > Channels edits the shared list file."""

    def test_sound_channels_edits_the_shared_list(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("no playwright here")
        import tempfile
        from vsapp.app import App
        from vsapp.registry import Registry
        from vsapp.server import serve
        from vsapp.tests.test_app import FakeAudio, FakeEngine
        d = tempfile.mkdtemp()
        app = App(os.path.join(d, "s.json"), FakeEngine(), Registry(), FakeAudio(), assets_dir=d)
        app.audio_map_path = os.path.join(d, "steezy", "audio_map.json")
        am.save(am.defaults(), app.audio_map_path)
        srv = serve(app, port=0, host="127.0.0.1")
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        try:
            pw = sync_playwright().start()
            b = pw.chromium.launch()
        except Exception as e:
            self.skipTest("no headless Chromium here: %s" % e)
        self.addCleanup(pw.stop)
        self.addCleanup(b.close)
        p = b.new_page()
        errors = []
        p.on("pageerror", lambda e: errors.append(str(e)))
        p.goto("http://127.0.0.1:%d/" % srv.server_address[1])
        p.wait_for_function("typeof openSound === 'function' && typeof S !== 'undefined' && S")
        p.evaluate("openSound()")
        p.wait_for_selector("#chui .chgrp")
        self.assertIn("picked in the lights app", p.inner_text("#chui"))
        p.click("#chui [data-grp=inputs]")
        p.click("#chui [data-ch='11']")
        p.click("#chui [data-act=drum]")
        p.wait_for_function("document.querySelector('#chui .chmsg').innerText.includes('is a drum')")
        self.assertIn(11, am.load(app.audio_map_path)[0]["groups"]["drums"])
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
