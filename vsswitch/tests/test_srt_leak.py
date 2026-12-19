"""srt_reader must not leak a pipe or a thread on every pass of its restart loop.

2026-12-19: on the Pi a saved USB camera that was not plugged in was declared as a phone with port None; its listener exited at once, the
loop spun about once a second, and every pass left one pipe open (and one thread waiting) until the app hit 1024 open files and
could no longer serve its pages (the control-room page answered 502)."""
import os
import queue
import threading
import time
import unittest

from vsswitch.run import srt_reader


def open_fds():
    for d in ("/dev/fd", "/proc/self/fd"):
        if os.path.isdir(d):
            return len(os.listdir(d))
    raise unittest.SkipTest("no fd directory")


class SrtReaderLeak(unittest.TestCase):
    def test_restart_loop_keeps_fds_and_threads_flat(self):
        stop = threading.Event()
        q = queue.Queue()
        # the listener exits at once, like ffmpeg does with nothing to listen on: the loop restarts it again and again
        t = threading.Thread(target=srt_reader, args=("t", 9999, "sh -c 'exit 0' --", q, stop), daemon=True)
        fds0, thr0 = open_fds(), threading.active_count()
        t.start()
        time.sleep(0.6)                                  # let it settle into the loop
        fds1, thr1 = open_fds(), threading.active_count()
        time.sleep(3.0)                                  # about 25 more passes
        fds2, thr2 = open_fds(), threading.active_count()
        stop.set()
        t.join(5)
        time.sleep(1.2)                                  # the last pass's helper thread ends
        self.assertFalse(t.is_alive())
        self.assertLessEqual(fds2 - fds1, 3, "open files grew by %d in 3 s" % (fds2 - fds1))
        self.assertLessEqual(thr2 - thr1, 3, "threads grew by %d in 3 s" % (thr2 - thr1))
        self.assertLessEqual(open_fds() - fds0, 3, "files still open after stop")


if __name__ == "__main__":
    unittest.main()
