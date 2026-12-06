"""vsapp/deskname.py: the desk's channel names, read from the Ui24's own web socket (checked live from the Pi on 2026-11-25:
`SETS^i.<n>.name^KICK`, 0-based inputs, one message per line inside a frame)."""
import unittest

from vsapp import deskname


def frame(payload: bytes) -> bytes:
    n = len(payload)
    if n < 126:
        return bytes([0x81, n]) + payload
    if n < 65536:
        return bytes([0x81, 126]) + n.to_bytes(2, "big") + payload
    return bytes([0x81, 127]) + n.to_bytes(8, "big") + payload


class FakeSock:
    def __init__(self, chunks):
        self.chunks, self.sent = list(chunks), b""

    def sendall(self, b):
        self.sent += b

    def recv(self, n):
        return self.chunks.pop(0) if self.chunks else b""

    def settimeout(self, t):
        pass

    def close(self):
        pass


DUMP = b"3:::SETD^i.0.mix^0.5\nSETS^i.0.name^KICK\nSETS^i.1.name^SNARE\nSETS^i.13.name^\nSETS^a.0.name^AUX\nSETS^i.4.name^Vox/Lead\n"


class ParseTests(unittest.TestCase):
    def test_input_names_by_desk_input_number_and_blank_ones_left_out(self):
        self.assertEqual({1: "KICK", 2: "SNARE", 5: "Vox/Lead"}, deskname.parse_names(DUMP))

    def test_frames_of_every_length_and_split_across_reads(self):
        big = b"x" * 70000
        data = frame(b"SETS^i.2.name^TOM\n") + frame(big) + frame(b"x" * 300 + b"\nSETS^i.3.name^BASS\n")
        got, rest = deskname.frames(data[:5])
        self.assertEqual([], got)
        got, rest = deskname.frames(data)
        self.assertEqual(3, len(got)); self.assertEqual(b"", rest)

    def test_usb_channels_carry_the_inputs(self):
        self.assertEqual({11: "KICK", 12: "SNARE", 15: "Vox/Lead"}, deskname.usb_names({1: "KICK", 2: "SNARE", 5: "Vox/Lead", 23: "LINE"}))


class ReadTests(unittest.TestCase):
    def test_reads_the_names_after_the_handshake(self):
        sock = FakeSock([b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n\r\n" + frame(DUMP[:DUMP.index(b"SETS^i.1")]), frame(DUMP[DUMP.index(b"SETS^i.1"):])])   # whole messages per frame, as the mixer sends
        self.assertEqual({1: "KICK", 2: "SNARE", 5: "Vox/Lead"}, deskname.read_names("desk", connect=lambda *a, **k: sock, wait_s=0))
        self.assertIn(b"GET /socket.io/1/websocket HTTP/1.1", sock.sent)

    def test_no_desk_is_none_not_an_error(self):
        def refuse(*a, **k):
            raise OSError("no route")
        self.assertIsNone(deskname.read_names("desk", connect=refuse))

    def test_a_desk_that_refuses_the_upgrade_is_none(self):
        self.assertIsNone(deskname.read_names("desk", connect=lambda *a, **k: FakeSock([b"HTTP/1.1 404 Not Found\r\n\r\n"])))


if __name__ == "__main__":
    unittest.main()
