import unittest

from vsapp import beatinput as bi


class RankTests(unittest.TestCase):
    def devs(self):
        return [{"index": 0, "name": "MacBook Pro Microphone", "channels": 1}, {"index": 1, "name": "BlackHole 2ch", "channels": 2},
                {"index": 2, "name": "USB Audio Device", "channels": 2}, {"index": 3, "name": "Behringer X32", "channels": 32},
                {"index": 4, "name": "MacBook Pro Speakers", "channels": 0}, {"index": 5, "name": "Something", "channels": 2}]

    def test_the_mixer_beats_an_aux_card_beats_a_loopback_beats_the_mac_mic(self):
        r = bi.rank(self.devs())
        self.assertEqual([3, 2, 1, 0, 5], [d["index"] for d in r])
        self.assertEqual(["mixer", "aux", "mac-output", "mac-mic", "other"], [d["kind"] for d in r])

    def test_outputs_without_an_input_are_left_out_and_no_inputs_is_an_empty_list(self):
        self.assertNotIn(4, [d["index"] for d in bi.rank(self.devs())])
        self.assertEqual([], bi.rank([{"index": 0, "name": "Speakers", "channels": 0}]))

    def test_an_input_that_cannot_be_opened_is_a_message_not_a_crash(self):
        m = bi.MacInput(lambda b: None)
        was = bi.list_inputs; bi.list_inputs = lambda: (_ for _ in ()).throw(RuntimeError("no permission"))
        self.addCleanup(setattr, bi, "list_inputs", was)
        self.assertFalse(m.start()); self.assertEqual("no permission", m.error); m.stop()
        bi.list_inputs = lambda: []
        self.assertFalse(m.start()); self.assertIn("no sound input", m.error)


if __name__ == "__main__":
    unittest.main()
