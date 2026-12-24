"""Tests for rb_tx_load.py against the fake radio. Run: python3 -m unittest discover -s tools"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rb_tx_load as tx  # noqa: E402
from test_rb_rx import FakeRadio  # noqa: E402

TOOL = os.path.join(HERE, "rb_tx_load.py")


def keyed(p):
    return p[:4] == b"\xef\xfe\x01\x02" and bool((p[11] | p[523]) & 1)


def end_cutoffs_later(test, folder):
    """A cutoff never gives up, and its cut command fails once the folder is gone. Its command line does not show
    the folder, but the environment it was started with does."""
    os.environ["RB_TEST_FOLDER"] = folder

    def end():
        for pid in filter(str.isdigit, os.listdir("/proc")):
            try:
                with open(f"/proc/{pid}/environ", "rb") as f:
                    if f"RB_TEST_FOLDER={folder}\0".encode() in f.read():
                        os.kill(int(pid), signal.SIGKILL)
            except OSError:
                pass
    test.addCleanup(end)


class Run(unittest.TestCase):
    def setUp(self):
        self.radio = FakeRadio()
        self.radio.start()
        self.addCleanup(lambda: (setattr(self.radio, "quit", True), self.radio.join()))
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        end_cutoffs_later(self, d.name)
        self.dir = d.name
        self.cut = os.path.join(d.name, "cut")

    def args(self, *extra):
        return [sys.executable, TOOL, "--port", str(self.radio.port), "--tx-freq", "7100000", "--rx-freq", "7099000",
                "--key", "0.5", "--out", os.path.join(self.dir, "t.iq"), "--cut-command", f"touch {self.cut}", *extra]

    def run_tool(self, *extra):
        return subprocess.run(self.args(*extra), capture_output=True, text=True, timeout=30)

    def test_refuses_without_the_load_confirmation(self):
        self.assertNotEqual(self.run_tool().returncode, 0)
        self.assertFalse(any(map(keyed, self.radio.received)))

    def test_keys_briefly_then_unkeys_and_stops(self):
        p = self.run_tool("--dummy-load-confirmed", "--drive", "32", "--amp", "0.5")
        self.assertEqual(p.returncode, 0, p.stderr)
        time.sleep(0.05)
        got = self.radio.received
        k = [i for i, x in enumerate(got) if keyed(x)]
        self.assertAlmostEqual(len(k) * 126 / 48000, 0.5, delta=0.08)
        self.assertEqual(got[-1][:4], b"\xef\xfe\x04\x00")
        after = [x for x in got[k[-1] + 1:] if x[:4] == b"\xef\xfe\x01\x02"]
        self.assertGreater(len(after) * 126 / 48000, 0.3)       # the host repeats MOX every 0.1 s
        regs = {f[0] & 0xFE: f[1:5] for x in got if keyed(x) for f in (x[11:16], x[523:528])}
        self.assertEqual(regs[0x12], bytes([32, 0, 0, 0]))      # drive set, PA and tuner bits off
        iq = np.frombuffer(got[k[5]][16:520], ">i2").reshape(-1, 4)
        self.assertAlmostEqual(np.hypot(*iq[:, 2:].T.astype(float)).max() / 32767, 0.5, delta=0.01)
        self.assertFalse(iq[:, :2].any())
        self.assertFalse(os.path.exists(self.cut))
        meta = json.load(open(os.path.join(self.dir, "t.iq.json")))
        self.assertGreater(meta["key_end_sample"], meta["key_start_sample"])

    def test_cutoff_fires_when_the_tool_is_killed(self):
        p = subprocess.Popen(self.args("--dummy-load-confirmed", "--key", "5"), stderr=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL)
        end = time.time() + 10
        while not any(map(keyed, self.radio.received)) and time.time() < end:
            time.sleep(0.05)
        p.send_signal(signal.SIGKILL)
        p.wait()
        time.sleep(1.5)
        self.assertTrue(os.path.exists(self.cut))

    def test_cutoff_fires_when_the_tool_stalls(self):
        p = subprocess.Popen(self.args("--dummy-load-confirmed", "--key", "5"), stderr=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL)
        end = time.time() + 10
        while not any(map(keyed, self.radio.received)) and time.time() < end:
            time.sleep(0.05)
        p.send_signal(signal.SIGSTOP)
        time.sleep(1.8)
        fired = os.path.exists(self.cut)
        p.kill()
        p.wait()
        self.assertTrue(fired)

    def test_interrupt_unkeys_first(self):
        p = subprocess.Popen(self.args("--dummy-load-confirmed", "--key", "5"), stderr=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL)
        end = time.time() + 10
        while not any(map(keyed, self.radio.received)) and time.time() < end:
            time.sleep(0.05)
        p.send_signal(signal.SIGINT)
        p.wait(10)
        time.sleep(0.05)
        self.assertEqual(self.radio.received[-1][:4], b"\xef\xfe\x04\x00")
        data = [x for x in self.radio.received if x[:4] == b"\xef\xfe\x01\x02"]
        self.assertFalse(any(map(keyed, data[-100:])))


class Limits(unittest.TestCase):
    def test_bad_requests_are_refused(self):
        base = dict(tx_freq=7100000, drive=0, amp=0.5, tones=[0.0], key=1.0)
        tx.check_request(**base)
        for change in (dict(tx_freq=1000000), dict(tx_freq=31000000), dict(drive=256), dict(drive=-1), dict(amp=1.1),
                       dict(key=5.1), dict(tones=[]), dict(tones=[25000.0])):
            with self.subTest(change), self.assertRaises(ValueError):
                tx.check_request(**{**base, **change})

    def test_keyed_packet_check(self):
        iq = tx.tone_samples(0, [0.0], 1.0)
        good = tx.keyed_packet(0, [(0x00, b"\0\0\0\x04"), (0x12, b"\x10\0\0\0")], iq)
        tx.check_keyed(good)
        with self.assertRaises(tx.TransmitRefused):        # PA bit
            tx.check_keyed(tx.keyed_packet(0, [(0x00, bytes(4)), (0x12, b"\x10\x08\0\0")], iq))
        with self.assertRaises(tx.TransmitRefused):        # CW register
            tx.check_keyed(tx.keyed_packet(0, [(0x00, bytes(4)), (0x1E, bytes(4))], iq))


if __name__ == "__main__":
    unittest.main()
