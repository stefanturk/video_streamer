"""The guest page's camera maths (vsapp/ui/vendor/filmcam.js) must match the phone app's CropMathTest / ZoomPolicy, number for number,
so a guest zooms exactly like a phone. Runs the real file under node."""
import json
import os
import shutil
import subprocess
import unittest

JS = os.path.join(os.path.dirname(__file__), "..", "ui", "vendor", "filmcam.js")
NODE = shutil.which("node")


def run(expr):
    out = subprocess.run([NODE, "-e", f"const F=require({json.dumps(os.path.abspath(JS))});console.log(JSON.stringify({expr}))"],
                         capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class FilmCamTests(unittest.TestCase):
    def test_scale_one_is_the_whole_picture(self):
        self.assertEqual({"left": 0, "top": 0, "size": 1}, run("F.cropWindow(0.9,0.1,1)"))

    def test_two_x_is_a_half_size_window_centred_on_the_spot(self):
        self.assertEqual({"left": 0.25, "top": 0.25, "size": 0.5}, run("F.cropWindow(0.5,0.5,2)"))

    def test_the_window_never_leaves_the_picture_and_slides_back_at_a_corner(self):
        self.assertEqual({"left": 0.5, "top": 0.5, "size": 0.5}, run("F.cropWindow(1,1,2)"))
        bad = run("""[0,0.05,0.5,0.97,1].flatMap(x=>[0,0.3,1].flatMap(y=>[1,1.3,2,3].map(s=>F.cropWindow(x,y,s))))
                     .filter(w=>w.left<0||w.top<0||w.left+w.size>1+1e-9||w.top+w.size>1+1e-9)""")
        self.assertEqual([], bad)

    def test_silly_values_are_clamped(self):
        w = run("F.cropWindow(5,-1,50)")
        self.assertEqual(0.25, w["size"]); self.assertGreaterEqual(w["top"], 0); self.assertLessEqual(w["left"] + w["size"], 1)
        self.assertEqual({"left": 0, "top": 0, "size": 1}, run("F.cropWindow(NaN,NaN,NaN)"))

    def test_it_eases_in_over_the_ramp_and_stays(self):
        r = run("""(()=>{const a=new F.Animator();a.set(0.5,0.5,2,4000,0);
                   return [a.scaleAt(0),a.scaleAt(1000),a.scaleAt(2000),a.scaleAt(3000),a.scaleAt(4000),a.scaleAt(60000),a.windowAt(60000).size]})()""")
        self.assertAlmostEqual(1, r[0], 4)
        self.assertTrue(1.2 < r[2] < 1.8, r)
        self.assertTrue(r[1] < r[2] < r[3], r)
        self.assertAlmostEqual(2, r[4], 4); self.assertAlmostEqual(2, r[5], 4); self.assertAlmostEqual(0.5, r[6], 4)

    def test_the_zoom_is_moving_almost_at_once_and_settles_gently(self):
        r = run("""(()=>{const a=new F.Animator();a.set(0.5,0.5,2,4000,0);
                   return [a.scaleAt(0),a.scaleAt(500),a.scaleAt(3500),a.scaleAt(4000)]})()""")
        self.assertGreater(r[1], 1.12, r)
        self.assertLess(r[3] - r[2], (r[1] - r[0]) / 3, r)

    def test_it_eases_out_from_wherever_it_is(self):
        r = run("""(()=>{const a=new F.Animator();a.set(0.5,0.5,2,4000,0);a.set(0.5,0.5,1,4000,2000);
                   return [a.scaleAt(2000),a.scaleAt(4000),a.scaleAt(6000)]})()""")
        self.assertGreater(r[0], 1.2); self.assertLess(r[1], r[0]); self.assertAlmostEqual(1, r[2], 4)

    def test_a_second_zoom_heads_straight_for_the_new_spot_not_the_old_one(self):
        # zoomed on the top left, eased back out, then a zoom on the bottom right: the picture must never lean toward the old spot
        r = run("""(()=>{const a=new F.Animator();a.set(0.1,0.1,2,1200,0);a.set(0.1,0.1,1,1500,1200);a.set(0.9,0.9,2,1200,10000);
                   return [0,50,100,200,400,600,900,1200].map(t=>{const w=a.windowAt(10000+t);return [w.left+w.size/2,w.top+w.size/2]})})()""")
        for cx, cy in r:
            self.assertGreaterEqual(cx, 0.5 - 1e-9, r); self.assertGreaterEqual(cy, 0.5 - 1e-9, r)

    def test_ramp_zero_jumps(self):
        r = run("(()=>{const a=new F.Animator();a.set(0.2,0.2,2,4000,0);a.set(0.2,0.2,1,0,1000);return a.scaleAt(1000)})()")
        self.assertAlmostEqual(1, r, 4)

    def test_active_while_zoomed_or_easing_and_idle_when_back_at_one(self):
        r = run("""(()=>{const a=new F.Animator();
          const idle=a.active(0,1); a.set(0.5,0.5,2,1000,0); const going=a.active(500,1);
          a.set(0.5,0.5,1,1000,1000); const backing=a.active(1500,1), done=a.active(2100,1), lens=a.active(2100,2);
          return [idle,going,backing,done,lens]})()""")
        self.assertEqual([False, True, True, False, True], r)

    def test_a_digital_lens_goes_back_to_the_middle_when_the_hold_to_zoom_lets_go(self):
        r = run("""(()=>{const a=new F.Animator();a.set(0.9,0.2,2,0,0);       // held at the top right
                   const held=a.windowAt(0,2); a.set(0.9,0.2,1,1000,1000);   // let go (the server keeps the old spot)
                   return [held, a.windowAt(2000,2), a.windowAt(1500,2)]})()""")
        held, back, mid = r
        self.assertAlmostEqual(0.25, held["size"], 4)                      # 2x lens times 2x crop
        self.assertAlmostEqual(0.25, back["left"], 4); self.assertAlmostEqual(0.25, back["top"], 4)    # the plain 2x window, centred
        self.assertAlmostEqual(0.5, back["size"], 4)
        self.assertTrue(back["left"] < mid["left"] < held["left"], r)       # drifts back evenly, never jumps

    def test_with_no_digital_lens_the_window_is_exactly_the_phone_apps(self):
        r = run("""(()=>{const a=new F.Animator();a.set(0.9,0.2,2,0,0);return [a.windowAt(0,1),F.cropWindow(0.9,0.2,2)]})()""")
        self.assertEqual(r[1], r[0])

    def test_tilt_is_the_angle_between_the_gravity_at_start_and_now_like_the_app(self):
        for ref, cur, want in (([0, 9.8, 0], [0, 9.8, 0], 0), ([0, 9.8, 0], [9.8, 0, 0], 90), ([0, 9.8, 0], [6.93, 6.93, 0], 45)):
            self.assertAlmostEqual(want, run(f"F.tiltDegrees({ref},{cur})"), delta=0.2)

    def test_tilt_is_unknown_without_a_reference_or_a_usable_reading(self):
        self.assertIsNone(run("F.tiltDegrees([0,0,0],[0,9.8,0])")); self.assertIsNone(run("F.tiltDegrees(null,[0,9.8,0])"))
        self.assertIsNone(run("F.tiltDegrees([0,9.8,0],[null,null,null])")); self.assertIsNone(run("F.tiltDegrees([0,9.8,0],[0,0,0])"))

    def test_battery_fields_follow_what_the_phone_reports(self):
        # on battery: percent and the browser's minutes-left estimate
        self.assertEqual({"battery_pct": 82, "charging": False, "minutes_left": 214},
                         run("F.batteryFields({level:0.82,charging:false,dischargingTime:12840})"))
        # no estimate (Infinity serialises as null in JSON, so test the helper's result shape): the field is left out, not made up
        self.assertEqual({"battery_pct": 40, "charging": False}, run("F.batteryFields({level:0.4,charging:false,dischargingTime:Infinity})"))
        # charging: no minutes-left (that is a discharge estimate)
        self.assertEqual({"battery_pct": 55, "charging": True}, run("F.batteryFields({level:0.55,charging:true,dischargingTime:Infinity})"))
        self.assertEqual({}, run("F.batteryFields(null)"))
        self.assertEqual({}, run("F.batteryFields({level:NaN,charging:false})"))

    def test_the_lens_steps_follow_the_cameras_range_with_the_same_slack_as_the_phone(self):
        self.assertEqual([1, 2, 3], run("F.availablePresets(1,3)"))
        self.assertEqual([0.5, 1, 2, 3], run("F.availablePresets(0.53,3)"))     # the Pixel ultrawide stops at 0.53
        self.assertEqual([1], run("F.availablePresets(1,1)"))
        self.assertEqual([1, 2, 3], run("F.availablePresets(0.9,3.05)"))

    def test_the_lit_step_tolerates_a_browser_reporting_1_998(self):
        self.assertEqual(2, run("F.litPreset(1.998)")); self.assertEqual(0.5, run("F.litPreset(0.52)"))
        self.assertIsNone(run("F.litPreset(1.5)")); self.assertIsNone(run("F.litPreset(undefined)"))


if __name__ == "__main__":
    unittest.main()


FILM = os.path.join(os.path.dirname(__file__), "..", "ui", "film.html")


def relay_run(host, reply):
    """Runs the page's real relayServers() under node with a fake location and fetch; returns {servers, fetched}."""
    src = open(FILM).read()
    a, b = src.index("let pubGen"), src.index("// --- the camera to MediaMTX")
    js = ("let fetched = []; const id = 'guest-ab12', cq = '&code=x'; const location = {hostname: %s};"
          "const fetch = async (u, o) => { fetched.push(u); return %s; };" % (json.dumps(host), reply)
          + src[a:b] + "(async () => { const s = await relayServers(); const s2 = await relayServers();"
          "console.log(JSON.stringify({servers: s, again: s2, fetched}));})();")
    out = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@unittest.skipUnless(NODE, "node is not installed")
class GuestRelayTests(unittest.TestCase):
    OK = "{ok: true, json: async () => ({iceServers: [{urls: ['turn:t'], username: 'u', credential: 'c'}]})}"

    def test_a_guest_on_the_internet_asks_at_every_publish_never_reusing_revoked_ones(self):
        r = relay_run("live.steezysound.com", self.OK)
        self.assertEqual("u", r["servers"][0]["username"])
        self.assertEqual(["/api/ice?id=guest-ab12&code=x"] * 2, r["fetched"])

    def test_publish_gives_up_when_a_newer_publish_started_and_clears_the_old_connection(self):
        src = open(FILM).read()
        i = src.index("async function publish()")
        body = src[i:i + 900]
        self.assertLess(body.index("pc = null"), body.index("await relayServers()"))
        self.assertLess(body.index("++pubGen"), body.index("await relayServers()"))
        self.assertIn("gen !== pubGen", body)

    def test_wifi_guests_never_ask(self):
        for host in ("host.local", "192.168.8.161", "pi.local"):
            r = relay_run(host, self.OK)
            self.assertEqual(([], []), (r["servers"], r["fetched"]), host)

    def test_a_refused_or_broken_answer_means_no_relay_not_a_dead_page(self):
        self.assertEqual([], relay_run("live.steezysound.com", "{ok: false}")["servers"])
        self.assertEqual([], relay_run("live.steezysound.com", "(() => { throw new Error('x'); })()")["servers"])


@unittest.skipUnless(NODE, "node is not installed")
class QualityLadderTests(unittest.TestCase):
    """2026-12-03: an iPhone with iOS 12 was asked for 1080p30 and sent about 2 fps. A phone now starts at 1080p, drops to 720p only
    while it is really struggling, and tries 1080p again later. Times are in ms; one reading of frames per second per second."""

    def play(self, script):
        # script: list of [seconds, fps]; returns [[t_seconds, "down"|"up"], ...] and the final size
        return run("""(()=>{const q=new F.QualityLadder(),ev=[];let t=0;
          for(const [secs,fps] of %s){for(let i=0;i<secs;i++){t+=1000;const r=q.feed(fps,t);if(r)ev.push([t/1000,r]);}}
          return {ev,height:q.size().height,width:q.size().width};})()""" % json.dumps(script))

    def test_a_healthy_phone_stays_at_1080p(self):
        r = self.play([[300, 30]])
        self.assertEqual([], r["ev"]); self.assertEqual((1920, 1080), (r["width"], r["height"]))

    def test_a_phone_stuck_at_two_fps_drops_to_720p_once(self):
        r = self.play([[60, 2]])
        self.assertEqual(1, len(r["ev"])); self.assertEqual("down", r["ev"][0][1]); self.assertEqual((1280, 720), (r["width"], r["height"]))

    def test_a_short_dip_does_not_drop_it(self):
        self.assertEqual([], self.play([[20, 30], [4, 8], [60, 30]])["ev"])

    def test_the_first_seconds_after_starting_do_not_count(self):
        self.assertEqual([], self.play([[5, 2], [60, 30]])["ev"])

    def test_missing_readings_never_drop_it(self):
        self.assertEqual([], run("(()=>{const q=new F.QualityLadder();const o=[];for(let t=1000;t<120000;t+=1000)o.push(q.feed(null,t));return o.filter(Boolean)})()"))

    def test_it_tries_1080p_again_only_after_a_minute_of_smooth_720p(self):
        r = self.play([[20, 2], [200, 30]])
        downs = [e for e in r["ev"] if e[1] == "down"]; ups = [e for e in r["ev"] if e[1] == "up"]
        self.assertEqual(1, len(downs)); self.assertEqual(1, len(ups))
        self.assertGreaterEqual(ups[0][0] - downs[0][0], 60); self.assertLess(ups[0][0] - downs[0][0], 70)
        self.assertEqual(1080, r["height"])

    def test_a_failed_try_waits_twice_as_long_before_the_next(self):
        r = self.play([[20, 2], [65, 30], [40, 2], [300, 30]])
        ups = [e[0] for e in r["ev"] if e[1] == "up"]; downs = [e[0] for e in r["ev"] if e[1] == "down"]
        self.assertEqual(2, len(downs)); self.assertGreaterEqual(len(ups), 2)
        self.assertGreaterEqual(ups[1] - downs[1], 120)

    def test_it_never_goes_below_720p(self):
        r = self.play([[600, 1]])
        self.assertEqual(1, len(r["ev"])); self.assertEqual(720, r["height"])


class FilmPageUsesTheLadderTests(unittest.TestCase):
    def test_the_guest_page_asks_for_the_ladders_size_and_feeds_it_the_encoder_rate(self):
        page = open(os.path.join(os.path.dirname(JS), "..", "film.html"), encoding="utf-8").read()
        self.assertIn("ladder.size()", page)
        self.assertIn("ladder.feed(", page)
        self.assertNotIn("ideal: 1920", page)                      # no hard-coded 1080p any more

    def test_the_stats_read_accepts_the_older_mediaType_name(self):
        page = open(os.path.join(os.path.dirname(JS), "..", "film.html"), encoding="utf-8").read()
        self.assertIn('r.mediaType === "video"', page)

    def test_the_page_notes_camera_preview_and_encoder_rates_to_the_log(self):
        page = open(os.path.join(os.path.dirname(JS), "..", "film.html"), encoding="utf-8").read()
        self.assertIn('vsLog("diag"', page)
        self.assertIn("getVideoPlaybackQuality", page)


@unittest.skipUnless(NODE, "node is not installed")
class PinnedSizeTests(unittest.TestCase):
    def test_a_pinned_size_never_moves_whatever_the_frame_rate(self):
        r = run("""(()=>{const q=new F.QualityLadder({width:854,height:480});let ev=[];
          for(let t=1000;t<300000;t+=1000){const m=q.feed(t<100000?1:30,t);if(m)ev.push(m);}return {ev,h:q.size().height};})()""")
        self.assertEqual({"ev": [], "h": 480}, r)


class FeaturedButtonTests(unittest.TestCase):
    def test_feature_me_turns_into_a_disabled_featured_while_the_guest_is_featured(self):
        # the owner, 2026-12-06: while a guest is featured the button reads FEATURED and cannot be pressed (the feature ends by itself)
        src = open(FILM).read()
        self.assertIn("feat.disabled = off || !!L.featured || onAir;", src)
        self.assertIn('label = "★ FEATURED"', src)
        self.assertNotIn("tap to stop", src)
