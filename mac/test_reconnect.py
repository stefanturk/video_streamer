import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import reconnect


def first_yes(cands, probe):
    return next((c for c in cands if probe(c)), None)


class FakePi:
    """Answers only the addresses in `up`."""
    def __init__(self, *up): self.up = set(up); self.asked = []
    def probe(self, url): self.asked.append(url); return url in self.up


class WatchTests(unittest.TestCase):
    def make(self, pi, cands=None, **kw):
        self.events = []
        self.cands = cands or (lambda origin: [origin])
        return reconnect.Watch("http://pi", pi.probe, lambda o: self.cands(o), lambda o: self.events.append(("lost", o)),
                               lambda o: self.events.append(("back", o)), find=first_yes, fail_after=3, **kw)

    def test_a_pi_that_goes_away_is_called_lost_only_after_several_failures_and_comes_back_by_itself(self):
        pi = FakePi("http://pi"); w = self.make(pi)
        w.step(); w.step()
        self.assertEqual([], self.events)
        pi.up.clear()
        w.step(); w.step()
        self.assertEqual([], self.events)                               # two misses: a busy Pi, not a lost one
        w.step()
        self.assertEqual([("lost", "http://pi")], self.events)
        w.step(); w.step()
        self.assertEqual([("lost", "http://pi")], self.events)          # told once
        pi.up.add("http://pi")
        w.step()
        self.assertEqual([("lost", "http://pi"), ("back", "http://pi")], self.events)
        w.step()
        self.assertEqual(2, len(self.events))

    def test_every_known_address_is_tried_and_the_one_that_answers_becomes_the_pi(self):
        pi = FakePi("http://second"); w = self.make(pi, cands=lambda o: [o, "http://first", "http://second"])
        pi.up.add("http://pi"); w.step(); pi.up.discard("http://pi")
        for _ in range(3): w.step()
        self.assertEqual("lost", self.events[0][0])
        w.step()
        self.assertEqual(("back", "http://second"), self.events[-1])
        self.assertEqual("http://second", w.origin)
        self.assertIn("http://first", pi.asked)                         # it did ask the first, which said no

    def test_the_address_list_is_asked_for_again_each_time_so_a_new_address_is_found(self):
        pi = FakePi(); lists = [["http://a"], ["http://a"], ["http://a", "http://new"]]
        calls = []
        def cands(origin):
            calls.append(origin); return lists[min(len(calls) - 1, 2)]
        w = self.make(pi, cands=cands)
        for _ in range(3): w.step()                                      # lost
        pi.up.add("http://new")                                          # DHCP gave it another address meanwhile
        w.step(); w.step()
        self.assertEqual(("back", "http://new"), self.events[-1])

    def test_the_pause_between_tries_grows_gently_and_stops_growing_and_starts_over_after_a_recovery(self):
        pi = FakePi(); w = self.make(pi)
        delays = [w.step() for _ in range(12)]
        lost_delays = delays[3:]
        self.assertEqual(sorted(lost_delays), lost_delays)               # never shrinks while lost
        self.assertLessEqual(max(lost_delays), 10.0); self.assertEqual(lost_delays[-1], lost_delays[-2])
        self.assertGreater(lost_delays[-1], lost_delays[0])
        pi.up.add("http://pi"); w.step()
        pi.up.clear()
        again = [w.step() for _ in range(4)]
        self.assertEqual(lost_delays[0], again[-1])                      # the first try after a new loss is quick again

    def test_a_probe_that_blows_up_counts_as_no_answer(self):
        def boom(url): raise RuntimeError("dns")
        events = []
        w = reconnect.Watch("http://pi", boom, lambda o: [o], lambda o: events.append("lost"), lambda o: events.append("back"), find=first_yes, fail_after=1)
        w.step(); w.step()
        self.assertEqual(["lost"], events)

    def test_run_keeps_going_until_stopped(self):
        import threading
        pi = FakePi(); w = self.make(pi); w.pause = lambda s: 0.01
        stop = threading.Event(); n = []
        orig = w.step
        def counted():
            n.append(1)
            if len(n) >= 6: stop.set()
            return orig()
        w.step = counted
        w.run(stop)
        self.assertGreaterEqual(len(n), 6)


class AddressBookTests(unittest.TestCase):
    def test_a_seen_address_is_kept_across_restarts_without_doubles_and_the_list_is_capped(self):
        d = tempfile.mkdtemp()
        for a in ("http://a", "http://b", "http://a"): reconnect.remember(d, a)
        self.assertEqual(["http://a", "http://b"], sorted(reconnect.seen(d)))
        for i in range(30): reconnect.remember(d, f"http://h{i}")
        self.assertLessEqual(len(reconnect.seen(d)), reconnect.KEEP)
        self.assertIn("http://h29", reconnect.seen(d))                    # the newest are kept

    def test_a_damaged_file_is_no_list(self):
        d = tempfile.mkdtemp(); open(os.path.join(d, reconnect.FILE), "w").write("{not json")
        self.assertEqual([], reconnect.seen(d))

    def test_candidates_put_the_current_address_first_then_what_was_seen_then_the_defaults_with_no_doubles(self):
        d = tempfile.mkdtemp(); reconnect.remember(d, "http://192.168.8.5"); reconnect.remember(d, "http://192.168.68.9")
        got = reconnect.candidates("http://192.168.68.9", d, saved="http://old", defaults=["showpi.local", "raspberrypi.local"])
        self.assertEqual("http://192.168.68.9", got[0])
        self.assertEqual(len(got), len(set(got)))
        for want in ("http://192.168.8.5", "http://old", "http://showpi.local", "http://showpi.local:9200", "http://raspberrypi.local"):
            self.assertIn(want, got)


class PageTests(unittest.TestCase):
    def test_the_lost_page_says_what_is_happening(self):
        h = reconnect.lost_page("Video Streamer")
        self.assertIn("Lost contact with the Pi, reconnecting", h)
        self.assertNotIn("<script", h.lower())                             # nothing on it to reach anything

    def test_the_way_back_keeps_the_path_and_the_hash_of_the_view(self):
        self.assertEqual("http://new/files#tab=2", reconnect.same_view("http://old:9200/files#tab=2", "http://new"))
        self.assertEqual("http://new/", reconnect.same_view("http://old/", "http://new"))
        self.assertEqual("http://new/", reconnect.same_view("", "http://new"))


if __name__ == "__main__":
    unittest.main()
