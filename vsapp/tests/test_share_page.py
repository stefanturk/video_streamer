"""The screen share page's zoom (vsapp/ui/share.html): the iPad's hold-to-zoom on a share crops the shared screen in the sharer's
browser, like a guest camera does. Runs the page's own makeCrop under node, with the real FilmCam maths and a fake canvas/sender."""
import os
import shutil
import subprocess
import unittest

UI = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui")

HARNESS = r"""
const fs = require("fs");
const src = fs.readFileSync(process.argv[1], "utf8");
const FilmCam = require(process.argv[2]);
const m = src.match(/function makeCrop\([^)]*\)\s*\{[\s\S]*?\n\}\n/); if (!m) throw new Error("makeCrop not found");
const makeCrop = new Function("return " + m[0])();
const must = (ok, why) => { if (!ok) throw new Error(why); };
let t = 0, sent = [], ticks = null, draws = [];
const cvTrack = {kind: "canvas", stopped: false, stop() { this.stopped = true; }};
const canvas = {width: 0, height: 0, captureStream: () => ({getVideoTracks: () => [cvTrack]}),
                getContext: () => ({drawImage: (...a) => draws.push(a.slice(1, 5))})};
const crop = makeCrop({anim: new FilmCam.Animator(), now: () => t, video: {videoWidth: 1920, videoHeight: 1080}, canvas,
                       settings: () => ({width: 1920, height: 1080}), out: tr => sent.push(tr ? tr.kind : "screen"),
                       every: fn => { ticks = fn; return () => { ticks = null; }; }});
const run = (ms) => { for (let i = 0; i < ms / 33; i++) { t += 33; if (ticks) ticks(); } };
CHECK
"""


def run(check):
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("node is not installed")
    r = subprocess.run([node, "-e", HARNESS.replace("CHECK", check), os.path.join(UI, "share.html"), os.path.join(UI, "vendor", "filmcam.js")],
                       capture_output=True, text=True, timeout=20)
    return r.returncode, r.stderr


class ShareZoomTests(unittest.TestCase):
    def check(self, js):
        rc, err = run(js)
        self.assertEqual(0, rc, err)

    def test_a_crop_sends_the_zoomed_canvas_and_the_zoom_out_goes_back_to_the_screen(self):
        self.check(r"""
            must(sent.length === 0, "nothing changes before a zoom");
            crop.command({cmd: "crop", x: 0.25, y: 0.75, scale: 2, ramp_s: 1.2});
            must(sent.join() === "canvas", "the zoom sends the canvas: " + sent);
            must(canvas.width === 1920 && canvas.height === 1080, "the canvas is the screen's size");
            run(1500);
            const [sx, sy, sw, sh] = draws[draws.length - 1];
            must(sw === 960 && sh === 540 && sx === 0 && sy === 540, "zoomed 2x on the bottom left: " + draws[draws.length - 1]);
            crop.command({cmd: "crop", x: 0.25, y: 0.75, scale: 1, ramp_s: 1.5});
            run(1000); must(sent.join() === "canvas", "still easing out: still the canvas");
            run(1000); must(sent.join() === "canvas,screen", "eased out: straight from the screen again: " + sent);
            must(cvTrack.stopped && ticks === null, "the canvas and its timer stop");
        """)

    def test_other_commands_and_a_stop_while_zoomed(self):
        self.check(r"""
            crop.command({cmd: "keyframe"}); crop.command({cmd: "level"});
            must(sent.length === 0, "only a crop zooms");
            crop.command({cmd: "crop", x: 0.5, y: 0.5, scale: 2, ramp_s: 0});
            crop.stop();
            must(sent.join() === "canvas,screen" && ticks === null, "stopping the share drops the zoom: " + sent);
        """)

    def test_the_page_hands_its_commands_to_the_crop_and_ticks_from_a_worker(self):
        page = open(os.path.join(UI, "share.html")).read()
        self.assertIn('<script src="/vendor/filmcam.js"></script>', page)
        self.assertIn("crop.command(", page)
        self.assertIn("new Worker(", page)          # a background tab stops requestAnimationFrame; a worker's timer keeps going


class ClosedWordingTests(unittest.TestCase):
    def test_filming_closed_says_so_and_does_not_blame_the_show(self):
        # the owner, 2026-11-22: streaming (not recording), Filming closed, the share said "Wait for the show to begin": he read it as
        # "shares only work while recording". Closed is the Filming switch in the Stream menu, so say that.
        for page in ("share.html", "film.html"):
            h = open(os.path.join(UI, page)).read()
            self.assertIn('L.closed) why = "<b>Filming is closed for now.</b>', h, page)
